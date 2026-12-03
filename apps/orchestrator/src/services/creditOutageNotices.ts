/**
 * Tell the people a credit outage concerns: once when OpenRouter starts
 * refusing a key for lack of credit, once when it answers again (D437).
 *
 * Found on production 2026-12-02: the installation's key was refused from
 * 2026-11-25 21:19 UTC. The first Telegram message came 43 hours later, after a
 * scheduled scan had failed three times, and said "the model call failed during
 * the scan". The one notice before it - explanations falling back to templates -
 * was raised in quiet hours and waited a day for the digest.
 *
 * So these two notices are their own kind, with three rules:
 *
 * - **They name the cause and the remedy.** Which key, which limit OpenRouter
 *   named, and what to do about it (`messages.creditOutage`).
 * - **Quiet hours and a mute hold them; they do not send them to the digest.**
 *   Nothing is written while one is held, and every sweep asks again, so the
 *   message goes out within a sweep of the hold ending - as a held trade
 *   proposal does (D420) - and not with the next day's digest. The severity
 *   floor does not apply: this is not a finding to be weighed, it is the reason
 *   there will be no findings.
 * - **Once each.** The claim is a `notifications` row keyed by the outage, the
 *   recipient and the kind, taken before the send (`notifications.ts` argues the
 *   order). An "ended" notice goes only to someone whose "started" one was sent.
 *
 * Called straight after a scheduled scan, which is where an outage is usually
 * first met, and by the 15-minute proposal sweep, which is what sends a notice
 * that was held and one for an outage met anywhere else (Ask, a manual scan,
 * research, whose run outlives the request that started it).
 *
 * Never throws: it reports on work that has already finished.
 */

import {
  claimNotification,
  getOrCreateUserSettings,
  getUser,
  listCreditOutageNoticesDue,
  settleNotification,
  type CreditOutageNoticeRow,
} from '../db/queries.js';
import { logger } from '../logger.js';
import { messagesFor, type NoticeText } from '../notify/messages.js';
import type { Notifier } from '../notify/notifier.js';
import { routeFinding } from './notificationPolicy.js';
import { settingsForNotification } from './notifications.js';

/** Interrupts when it is sent: the user's model work has stopped, or started again. */
export const CREDIT_NOTICE_SEVERITY = 'high';

export interface CreditOutageNoticesResult {
  /** Sent now. */
  sent: number;
  /** Held by quiet hours or a mute; asked again on the next sweep. */
  held: number;
  /** Claimed, and the channel could not deliver. */
  failed: number;
}

type NoticeKind = 'credit_outage' | 'credit_restored';

function kindOf(row: CreditOutageNoticeRow): NoticeKind {
  return row.ended_at === null ? 'credit_outage' : 'credit_restored';
}

/** One row per outage, recipient and kind, on one channel. */
export function creditNoticeDedupeKey(channel: string, kind: NoticeKind, outageId: string, userId: string): string {
  return `${channel}:${kind}:${outageId}:${userId}`;
}

/** The notice's words in `language`. */
export function creditNoticeText(row: CreditOutageNoticeRow, language: string): NoticeText {
  const key = row.key_owner === null ? 'installation' : 'own_key';
  const messages = messagesFor(language).creditOutage;
  return row.ended_at === null ? messages.started(key, row.limit_kind) : messages.ended(key);
}

export async function announceCreditOutages(notifier: Notifier, now: Date = new Date()): Promise<CreditOutageNoticesResult> {
  const result: CreditOutageNoticesResult = { sent: 0, held: 0, failed: 0 };
  let due: CreditOutageNoticeRow[];
  try {
    due = await listCreditOutageNoticesDue(notifier.channel);
  } catch (error) {
    logger().warn({ err: error }, 'credit_outage.notices_list_failed');
    return result;
  }
  for (const row of due) {
    try {
      const [settings, user] = await Promise.all([getOrCreateUserSettings(row.recipient_id), getUser(row.recipient_id)]);
      const routing = settingsForNotification(settings, user?.timezone ?? 'UTC');
      const route = routeFinding(CREDIT_NOTICE_SEVERITY, routing, now, { floor: 'ignored' });
      if (route.route !== 'push') {
        result.held += 1;
        continue;
      }
      const kind = kindOf(row);
      const claim = await claimNotification({
        userId: row.recipient_id,
        agentId: row.agent_id,
        channel: notifier.channel,
        refKind: kind,
        refId: row.outage_id,
        route: route.route,
        reason: route.reason,
        status: 'pending',
        dedupeKey: creditNoticeDedupeKey(notifier.channel, kind, row.outage_id, row.recipient_id),
      });
      // Another sweep, or the scan that met the outage, has this one.
      if (claim === null) continue;
      const text = creditNoticeText(row, routing.language);
      const delivery = await notifier
        .send({
          userId: row.recipient_id,
          title: text.headline,
          body: text.explanation,
          severity: CREDIT_NOTICE_SEVERITY,
          language: routing.language,
        })
        .catch((error: Error) => ({ delivered: false, error: error.message }));
      if (delivery.delivered) {
        await settleNotification(claim.id, 'sent');
        result.sent += 1;
      } else {
        await settleNotification(claim.id, 'failed', delivery.error);
        result.failed += 1;
      }
    } catch (error) {
      // One recipient's notice must not stop the others'.
      logger().warn({ err: error, outageId: row.outage_id, userId: row.recipient_id }, 'credit_outage.notice_failed');
    }
  }
  if (result.sent + result.held + result.failed > 0) logger().info({ ...result }, 'credit_outage.notices');
  return result;
}
