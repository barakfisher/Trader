/**
 * Notification fan-out: taking what a scan found and deciding who hears about
 * it, on which channel, and when.
 *
 * The policy is in `notificationPolicy.ts`, the channels are behind `Notifier`,
 * and the SQL is in `db/queries.ts`. This module is the seam, and it owns one
 * thing the other three cannot: the **order of operations** around a message
 * that cannot be recalled.
 *
 * That order is claim, send, settle:
 *
 *   1. `claimNotification` inserts the row. Unique `dedupe_key`, so the insert
 *      either wins or tells us somebody already has it.
 *   2. The channel sends.
 *   3. `settleNotification` records what happened.
 *
 * Sending first and recording afterwards is the obvious alternative and it is
 * wrong: a crash between the two loses the record of a message the user has
 * already read, and the retry sends it a second time. Claiming first fails in
 * the other direction - a crash leaves a `pending` row for a message that never
 * went out, which the digest will pick up. A missing alert is recoverable and a
 * duplicated one is not, so the window belongs on that side.
 *
 * Nothing here decides *whether* a finding is worth telling anybody. That is
 * `routeFinding`, and it runs before the claim so that a suppressed
 * notification is recorded with its reason rather than leaving no trace - see
 * migration 0007 for why "we chose not to tell you" and "we failed to tell you"
 * must not look the same afterwards.
 */

import type { EvidenceChecked, LocalizedTexts } from '@traders/shared';

import {
  claimNotification,
  getOrCreateUserSettings,
  listNarrationTransitions,
  listPendingDigest,
  settleNotification,
  type NotificationToRecord,
  type UserRow,
} from '../db/queries.js';
import { logger } from '../logger.js';
import { messagesFor, observationTextIn, type Messages } from '../notify/messages.js';
import { groupAlerts, withMarketLine, type AlertGroup } from './holdingAlerts.js';
import { announcementFor } from './narrationNotice.js';
import type { Notifier, OutboundNotification } from '../notify/notifier.js';
import {
  notificationDedupeKey,
  routeFinding,
  type NotificationSettings,
  type NotificationRoute,
} from './notificationPolicy.js';

/** A finding worth considering for delivery. */
export interface NotifiableFinding {
  /**
   * What `ref_id` points at: an observation, a proposal, a narration
   * transition (`narrationWatch.ts`), a model fallback, or the run of a
   * scheduled scan that gave up (D298), or the run of a scheduled research
   * that stopped for a reason the user has to act on (D445).
   */
  refKind: 'observation' | 'proposal' | 'narration' | 'model_fallback' | 'run' | 'open_approval' | 'research';
  refId: string;
  severity: string;
  headline: string;
  explanation: string | null;
  /** The same words in each translated language (`observations.localized`). */
  localized: LocalizedTexts;
  /** Set when the user can act on this, so a channel can offer buttons. */
  proposalId?: string;
  /**
   * The proposal is an agent's buy or sell (D60): it is pushed whatever the
   * severity floor, and a channel offers Approve and Reject only.
   */
  trade?: boolean;
  /**
   * The proposal is a research view on the real portfolio (D392): pushed
   * whatever the severity floor, like a trade, and ending with the catalogue's
   * acknowledge-only and not-advice lines.
   */
  research?: boolean;
  /** D70: a sell made while the market is open is pushed through quiet hours. */
  urgent?: boolean;
  /**
   * D431: the trade's approval was refused for a moved price and it may be
   * re-checked - the open's refusal - so a channel offers Re-check beside
   * Approve and Reject.
   */
  recheck?: boolean;
  /** A trade proposal's "Evidence checked" line: what the agent's scan looked at. */
  evidenceChecked?: EvidenceChecked;
  /**
   * A trade proposal raised while its market is closed: when it next opens
   * (ISO 8601 UTC, from the exchange calendar). The message then begins by
   * saying so, since Approve is refused until then.
   */
  marketOpensAt?: string;
  /** D400: the approval for the open this newer trade proposal replaced. */
  replacesOpenApproval?: { side: 'buy' | 'sell'; quantity: string; symbol: string };
  /**
   * A trade proposal announced after its hold ended (D420): when the agent
   * raised it (ISO 8601 UTC) and what held it. The message then begins by
   * saying so.
   */
  heldSince?: { raisedAt: string; reason: 'quiet_hours' | 'muted' };
  /**
   * The observation's rule, subject and evidence. Present for scan findings, so
   * a move and a drawdown on one holding can be sent as one message (decision
   * 148); a finding without them is always sent on its own.
   */
  kind?: string;
  subjectRef?: string | null;
  evidence?: unknown;
}

export interface FanOutResult {
  /** Sent now, on a real channel. Counted per finding: a merged pair is two. */
  pushed: number;
  /** Deferred into the digest: quiet hours, a mute, or below the floor. */
  deferred: number;
  /** Already claimed by an earlier run. Expected to be non-zero on a re-scan. */
  duplicate: number;
  /** Claimed and attempted, but the channel could not deliver. */
  failed: number;
  /** Why each deferral happened, for the run stats. */
  reasons: Record<string, number>;
}

/** The channel a route is delivered on. `feed_only` reaches no channel at all. */
function channelFor(route: NotificationRoute, notifier: Notifier): string | null {
  if (route === 'push') return notifier.channel;
  if (route === 'digest') return 'digest';
  return null;
}

/** A merged pair's one message, in the user's language (decision 148). */
function mergedOutbound(
  group: AlertGroup<NotifiableFinding>,
  lead: NotifiableFinding,
  userId: string,
  language: string,
): OutboundNotification {
  const text = group.render!(messagesFor(language));
  return {
    userId,
    title: text.headline,
    body: text.explanation,
    proposalId: lead.proposalId,
    severity: group.severity,
    language,
  };
}

function withEvidenceChecked<T extends { explanation: string | null }>(
  text: T,
  finding: Pick<NotifiableFinding, 'evidenceChecked'>,
  messages: Messages,
): T {
  if (finding.evidenceChecked === undefined) return text;
  const line = messages.evidenceChecked(finding.evidenceChecked);
  return { ...text, explanation: text.explanation ? `${text.explanation}\n\n${line}` : line };
}

function appendLine(text: string | null, line: string): string {
  return text ? `${text}\n\n${line}` : line;
}

/** The local calendar day of `at` in `timeZone`, as YYYY-MM-DD. */
function localDay(at: Date, timeZone: string): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(at);
}

/** A moment as the user's clock shows it, with its weekday when it is not today's. */
function clockAndDay(at: Date, now: Date, timeZone: string, messages: Messages): { day: string | null; time: string } {
  const time = new Intl.DateTimeFormat(messages.locale, {
    timeZone,
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(at);
  const day =
    localDay(at, timeZone) === localDay(now, timeZone)
      ? null
      : new Intl.DateTimeFormat(messages.locale, { timeZone, weekday: 'long' }).format(at);
  return { day, time };
}

/** "The market is still closed; it opens at 16:30", in the user's zone and language. */
export function marketClosedLine(opensAt: string, now: Date, timeZone: string, messages: Messages): string {
  return messages.tradeMarketClosed(clockAndDay(new Date(opensAt), now, timeZone, messages));
}

/** "Proposed on Thursday at 23:15, during your quiet hours", in the user's zone and language. */
export function heldLine(
  held: NonNullable<NotifiableFinding['heldSince']>,
  now: Date,
  timeZone: string,
  messages: Messages,
): string {
  return messages.tradeHeld({
    ...clockAndDay(new Date(held.raisedAt), now, timeZone, messages),
    reason: held.reason,
  });
}

function toOutbound(
  finding: NotifiableFinding,
  userId: string,
  settings: Pick<NotificationSettings, 'language' | 'timezone'>,
  now: Date,
): OutboundNotification {
  const language = settings.language;
  // The explanation is already evidence-validated prose from the scan, in
  // every language it was stored in; a channel never composes its own, because
  // a figure that did not come through the validator is a figure nobody checked.
  // Two catalogue lines may be added, each filled from a record rather than
  // composed: the market line under a move (decision 149), from the move's own
  // evidence; and under a trade proposal, what its scan checked, from the scan's
  // transcript.
  // A trade proposal ends with the catalogue's not-advice line (D385).
  const messages = messagesFor(language);
  const text = withEvidenceChecked(
    withMarketLine(observationTextIn(finding, language), finding, messages),
    finding,
    messages,
  );
  // A research view ends with what approving does and the not-advice line (D392).
  // A trade raised while its market is closed starts with when it opens: Approve
  // is refused until then, and the message is the one place the user decides.
  const opening =
    finding.trade === true && finding.marketOpensAt !== undefined
      ? appendLine(marketClosedLine(finding.marketOpensAt, now, settings.timezone, messages), text.explanation ?? '')
      : text.explanation;
  const replacing =
    finding.trade === true && finding.replacesOpenApproval !== undefined
      ? appendLine(messages.openApproval.replaces(finding.replacesOpenApproval), opening ?? '')
      : opening;
  // A proposal announced after its hold ended says first when it was raised:
  // its price is that moment's, and the message arrives hours later (D420).
  const explanation =
    finding.trade === true && finding.heldSince !== undefined
      ? appendLine(heldLine(finding.heldSince, now, settings.timezone, messages), replacing ?? '')
      : replacing;
  const body =
    finding.trade === true
      ? appendLine(explanation, messages.tradeNotAdvice)
      : finding.research === true
        ? appendLine(appendLine(text.explanation, messages.researchAcknowledgeOnly), messages.researchNotAdvice)
        : (text.explanation ?? '');
  return {
    userId,
    title: text.headline,
    body,
    proposalId: finding.proposalId,
    ...(finding.trade === true ? { trade: true } : {}),
    ...(finding.trade === true && finding.marketOpensAt !== undefined ? { atOpen: true } : {}),
    ...(finding.recheck === true && finding.proposalId !== undefined ? { trade: true, recheck: true } : {}),
    severity: finding.severity,
    language,
  };
}

/**
 * Route, claim and deliver a batch of findings.
 *
 * Failures are per-message: one channel error must not abandon the rest of the
 * batch, because the alternative is that a single unreachable message silences
 * every finding behind it in the list.
 *
 * A move and a drawdown on one holding go out as one message (decision 148,
 * `holdingAlerts.ts`), but each keeps its own row and dedupe key.
 */
export async function fanOut(
  userId: string,
  agentId: string,
  findings: NotifiableFinding[],
  settings: NotificationSettings,
  notifier: Notifier,
  now: Date = new Date(),
): Promise<FanOutResult> {
  const result: FanOutResult = {
    pushed: 0,
    deferred: 0,
    duplicate: 0,
    failed: 0,
    reasons: {},
  };

  for (const group of groupAlerts(findings)) {
    // A merged pair is routed once, at its stronger severity: the user is told
    // about the fall as a whole or not at all, never about half of it.
    const lead = group.members[0]!;
    const decision = routeFinding(group.severity, settings, now, {
      // What the open did with a trade the user approved for it (D398) answers
      // their own act, so it ignores the floor as the proposal did.
      floor: lead.trade === true || lead.research === true || lead.refKind === 'open_approval' ? 'ignored' : 'applies',
      quietHours: lead.urgent === true ? 'ignored' : 'apply',
    });
    const channel = channelFor(decision.route, notifier);
    if (channel === null) continue;

    // One row per finding, merged or not: the dedupe key stays the finding's,
    // so a re-scan of either half is still recognised as already sent.
    const claimed: { finding: NotifiableFinding; id: string }[] = [];
    for (const finding of group.members) {
      const record: NotificationToRecord = {
        userId,
        agentId,
        channel,
        refKind: finding.refKind,
        refId: finding.refId,
        route: decision.route,
        reason: decision.reason,
        // A digest entry is claimed now and delivered later, so it stays
        // 'pending' until the digest run collects it. A push is settled below.
        status: 'pending',
        dedupeKey: notificationDedupeKey(channel, finding.refKind, finding.refId),
      };
      const claim = await claimNotification(record);
      if (claim === null) {
        // Somebody already holds this key. Not an error and not worth a log
        // line per finding: on a re-scan this is the common case.
        result.duplicate += 1;
        continue;
      }
      claimed.push({ finding, id: claim.id });
      result.reasons[decision.reason] = (result.reasons[decision.reason] ?? 0) + 1;
    }
    if (claimed.length === 0) continue;

    if (decision.route === 'digest') {
      result.deferred += claimed.length;
      continue;
    }

    // The merged sentence only when this run holds both halves. If an earlier
    // run already sent one, the other goes out alone in its own words rather
    // than repeating what the user has read.
    const outbound: { message: OutboundNotification; rows: string[] }[] =
      group.render !== undefined && claimed.length === group.members.length
        ? [{ message: mergedOutbound(group, lead, userId, settings.language), rows: claimed.map((c) => c.id) }]
        : claimed.map((c) => ({ message: toOutbound(c.finding, userId, settings, now), rows: [c.id] }));

    for (const { message, rows } of outbound) {
      try {
        const delivery = await notifier.send(message);
        for (const row of rows) {
          if (delivery.delivered) {
            await settleNotification(row, 'sent');
          } else {
            // The error is stored on the row, not only logged: the question
            // "why did this not arrive?" is usually asked long after a log
            // retention window has closed.
            await settleNotification(row, 'failed', delivery.error);
          }
        }
        if (delivery.delivered) result.pushed += rows.length;
        else result.failed += rows.length;
      } catch (error) {
        // A channel that throws is a channel that failed; it must not take the
        // rest of the batch with it.
        for (const row of rows) await settleNotification(row, 'failed', (error as Error).message);
        result.failed += rows.length;
        logger().warn(
          { userId, refIds: claimed.map((c) => c.finding.refId), channel, err: error },
          'notification.channel_threw',
        );
      }
    }
  }

  logger().info({ userId, ...result }, 'notification.fan_out');
  return result;
}

/**
 * Turn the settings row into what the policy needs.
 *
 * The timezone comes from `users`, not from `user_settings`: it is the identity
 * of a user's day and is read by everything that resolves "today", so quiet
 * hours borrow it rather than storing a second copy that could drift.
 */
export function settingsForNotification(
  settings: {
    notify_severity: string;
    quiet_hours_start: string | null;
    quiet_hours_end: string | null;
    muted_until: Date | null;
    language: string;
  },
  timezone: string,
): NotificationSettings {
  return {
    notifySeverity: settings.notify_severity,
    quietHoursStart: settings.quiet_hours_start,
    quietHoursEnd: settings.quiet_hours_end,
    mutedUntil: settings.muted_until,
    timezone,
    language: settings.language,
  };
}


export interface DigestResult {
  /** Findings rolled into this digest. Zero is a quiet day, not a failure. */
  entries: number;
  delivered: boolean;
  error?: string;
}

/**
 * Deliver everything that was deferred, as one message.
 *
 * Batching is the point. Ten separate alerts held back overnight and then
 * released at 07:00 are ten interruptions the quiet hours did nothing to
 * prevent - they were only postponed into a pile. One message with ten lines is
 * what the user was actually promised.
 *
 * The digest is settled **all-or-nothing**: either every entry it covered is
 * marked sent, or none is. Marking them individually as they are rendered would
 * mean a channel failure halfway through left some findings marked delivered
 * inside a message that never arrived - and, unlike a missing row, that is not
 * recoverable, because the next digest would skip exactly the entries nobody
 * ever saw.
 */
export async function sendDigest(user: UserRow, notifier: Notifier): Promise<DigestResult> {
  const pending = await listPendingDigest(user.id);
  // Read first, for the language every line below is written in. The mute it
  // also carries is applied further down.
  const settings = await getOrCreateUserSettings(user.id);
  const messages = messagesFor(settings.language);
  // A narration notice is not a finding, and counting it as one would tell the
  // user something moved in the market. It gets its own line, naming the state.
  // A model's fallback notice (D286) is not a finding either, for the same reason,
  // nor is a scheduled scan that gave up (D298).
  // Nor is what the open did with an approval (D398): the message said it, and
  // the digest only counts it.
  // Nor is a scheduled research run that stopped (D445): a line of its own, never
  // counted with the scans that gave up.
  const notices = new Set(['narration', 'model_fallback', 'run', 'open_approval', 'research']);
  const findings = pending.filter((entry) => !notices.has(entry.ref_kind));
  const modelFallbacks = pending.filter((entry) => entry.ref_kind === 'model_fallback').length;
  const fallbackLine = modelFallbacks > 0 ? messages.modelFallback.digestLine(modelFallbacks) : null;
  const scansGaveUp = pending.filter((entry) => entry.ref_kind === 'run').length;
  const gaveUpLine = scansGaveUp > 0 ? messages.scheduledScans.digestLine(scansGaveUp) : null;
  const researchStopped = pending.filter((entry) => entry.ref_kind === 'research').length;
  const researchLine = researchStopped > 0 ? messages.scheduledResearch.digestLine(researchStopped) : null;
  const openApprovals = pending.filter((entry) => entry.ref_kind === 'open_approval').length;
  const openApprovalLine = openApprovals > 0 ? messages.openApproval.digestLine(openApprovals) : null;
  const narrationLine = renderNarrationLine(
    await listNarrationTransitions(
      user.id,
      pending.filter((entry) => entry.ref_kind === 'narration').map((entry) => entry.ref_id),
    ),
    settings.language,
  );
  if (pending.length === 0) {
    return { entries: 0, delivered: false };
  }

  // Read but not enforced here: quiet hours gate *interruptions*, and the
  // digest is the thing a deferred finding was deferred *into*. Applying the
  // window twice would defer the digest for being a notification, which is the
  // one message that must not be.
  const muted =
    settings.muted_until !== null && settings.muted_until.getTime() > Date.now();

  const delivery = muted
    ? { delivered: false, error: 'the user is muted, so the digest was held' }
    : await notifier
        .send({
          userId: user.id,
          title: messages.digest.title(
            findings.length,
            narrationLine !== null,
            modelFallbacks,
            scansGaveUp,
            openApprovals,
            researchStopped,
          ),
          // The digest names how many findings and of what kind. It does not
          // restate their figures: those were evidence-validated when the
          // observation was written, and re-rendering them here would be a
          // second place for a number to drift from the evidence behind it.
          body: [
            findings.length > 0 ? summariseDigest(findings, messages) : null,
            narrationLine,
            fallbackLine,
            gaveUpLine,
            researchLine,
            openApprovalLine,
          ]
            .filter((part): part is string => part !== null)
            .join('\n\n'),
          severity: 'info',
          language: settings.language,
        })
        .catch((error: Error) => ({ delivered: false, error: error.message }));

  for (const entry of pending) {
    await settleNotification(
      entry.id,
      delivery.delivered ? 'sent' : 'failed',
      delivery.delivered ? undefined : delivery.error,
    );
  }

  logger().info(
    { userId: user.id, entries: pending.length, delivered: delivery.delivered },
    'notification.digest',
  );
  return {
    entries: pending.length,
    delivered: delivery.delivered,
    ...(delivery.error === undefined ? {} : { error: delivery.error }),
  };
}

/**
 * The state explanations are in *now*, as of the last deferred transition. Only
 * the last one: two held notices that cancel out ("templates", then "model
 * again") would otherwise read as a history the user has to replay, when the
 * only thing they can act on is where it ended.
 */
export function renderNarrationLine(
  transitions: { to_state: string }[],
  language: string = 'en',
): string | null {
  const last = transitions.at(-1);
  return last === undefined ? null : announcementFor(last.to_state, language).headline;
}

/** One line per reason, so the digest says why each group was held back. */
function summariseDigest(entries: { reason: string }[], messages: Messages): string {
  const counts = new Map<string, number>();
  for (const entry of entries) {
    counts.set(entry.reason, (counts.get(entry.reason) ?? 0) + 1);
  }
  const labels: Record<string, string> = messages.digest.reasons;
  return [...counts.entries()]
    .map(([reason, count]) => messages.digest.reasonLine(count, labels[reason] ?? reason))
    .join('\n');
}
