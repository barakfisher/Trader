/**
 * Tell the people a credit warning concerns, once a level (D440, D441).
 *
 * The hourly reading (`credit_watch`, AI service) opens a warning when a key
 * has under $5 or 5 days of spend left, and a second at under $1 or 1 day.
 * This says each once, with the same rules as an outage's notice
 * (`creditOutageNotices.ts`, D437):
 *
 * - **It names the key, what is left, which limit binds, the days and the
 *   remedy** (`messages.creditWarning`).
 * - **Quiet hours and a mute hold it; it does not go to the digest.** Nothing is
 *   written while it is held, and the next sweep asks again.
 * - **Once each.** The claim is a `notifications` row keyed by the warning, the
 *   recipient and the kind, taken before the send.
 * - **One account, one message** (D441). The admin's own key and the
 *   installation's can spend from one OpenRouter account; when its balance is
 *   what binds, both keys' warnings of a level are one message, said as both
 *   keys', and each is claimed so neither is said again.
 *
 * Called after the hourly reading and by the 15-minute proposal sweep, which is
 * what sends a notice that was held. Never throws.
 */

import type { CreditWarningKey } from '@traders/shared';

import {
  claimNotification,
  getOrCreateUserSettings,
  getUser,
  listCreditWarningNoticesDue,
  settleNotification,
  type CreditWarningNoticeRow,
} from '../db/queries.js';
import { logger } from '../logger.js';
import { messagesFor, type NoticeText } from '../notify/messages.js';
import type { Notifier } from '../notify/notifier.js';
import { microUsd } from '../telegram/menu.js';
import { CREDIT_NOTICE_SEVERITY } from './creditOutageNotices.js';
import { routeFinding } from './notificationPolicy.js';
import { settingsForNotification } from './notifications.js';

export interface CreditWarningNoticesResult {
  sent: number;
  held: number;
  failed: number;
}

/** One message: a recipient, a level, and the warnings it says (one, or two keys on one account). */
export interface CreditWarningNotice {
  recipientId: string;
  agentId: string;
  key: CreditWarningKey;
  rows: CreditWarningNoticeRow[];
}

/** One row per warning, recipient and kind, on one channel. */
export function creditWarningDedupeKey(channel: string, warningId: string, userId: string): string {
  return `${channel}:credit_warning:${warningId}:${userId}`;
}

/**
 * The due rows as messages. Two rows for one recipient at one level, both
 * bound by the account and on the same account, are one message about both
 * keys (D441); every other row is its own.
 */
export function groupCreditWarningNotices(rows: CreditWarningNoticeRow[]): CreditWarningNotice[] {
  const notices: CreditWarningNotice[] = [];
  const byAccount = new Map<string, CreditWarningNotice>();
  for (const row of rows) {
    const key = row.key_owner === null ? 'installation' : 'own_key';
    if (row.binding === 'account' && row.account_ref !== null) {
      const group = `${row.recipient_id}:${row.level}:${row.account_ref}`;
      const existing = byAccount.get(group);
      if (existing) {
        existing.rows.push(row);
        if (existing.key !== key) existing.key = 'both';
        continue;
      }
      const notice: CreditWarningNotice = { recipientId: row.recipient_id, agentId: row.agent_id, key, rows: [row] };
      byAccount.set(group, notice);
      notices.push(notice);
      continue;
    }
    notices.push({ recipientId: row.recipient_id, agentId: row.agent_id, key, rows: [row] });
  }
  return notices;
}

/** The notice's words in `language`, from the figures the warning opened with. */
export function creditWarningText(notice: CreditWarningNotice, language: string): NoticeText {
  const messages = messagesFor(language);
  // The rows of one message share an account, so any of them has its figures; the lowest is said.
  const row = notice.rows.reduce((low, next) =>
    BigInt(next.remaining_micro_usd) < BigInt(low.remaining_micro_usd) ? next : low,
  );
  const remaining = microUsd(Math.max(0, Number(row.remaining_micro_usd)), messages);
  const days =
    row.days_left === null
      ? null
      : new Intl.NumberFormat(messages.numberLocale, { maximumFractionDigits: 1 }).format(
          // Shown, not computed with: the stored hundredths, printed to a tenth.
          Number(row.days_left),
        );
  return messages.creditWarning(row.level, notice.key, row.binding, remaining, days);
}

export async function announceCreditWarnings(notifier: Notifier, now: Date = new Date()): Promise<CreditWarningNoticesResult> {
  const result: CreditWarningNoticesResult = { sent: 0, held: 0, failed: 0 };
  let due: CreditWarningNoticeRow[];
  try {
    due = await listCreditWarningNoticesDue(notifier.channel);
  } catch (error) {
    logger().warn({ err: error }, 'credit_warning.notices_list_failed');
    return result;
  }
  for (const notice of groupCreditWarningNotices(due)) {
    try {
      const [settings, user] = await Promise.all([getOrCreateUserSettings(notice.recipientId), getUser(notice.recipientId)]);
      const routing = settingsForNotification(settings, user?.timezone ?? 'UTC');
      const route = routeFinding(CREDIT_NOTICE_SEVERITY, routing, now, { floor: 'ignored' });
      if (route.route !== 'push') {
        result.held += 1;
        continue;
      }
      const claims = [];
      for (const row of notice.rows) {
        const claim = await claimNotification({
          userId: notice.recipientId,
          agentId: notice.agentId,
          channel: notifier.channel,
          refKind: 'credit_warning',
          refId: row.warning_id,
          route: route.route,
          reason: route.reason,
          status: 'pending',
          dedupeKey: creditWarningDedupeKey(notifier.channel, row.warning_id, notice.recipientId),
        });
        if (claim !== null) claims.push(claim);
      }
      // Another sweep, or the hourly run, has this one.
      if (claims.length === 0) continue;
      const text = creditWarningText(notice, routing.language);
      const delivery = await notifier
        .send({
          userId: notice.recipientId,
          title: text.headline,
          body: text.explanation,
          severity: CREDIT_NOTICE_SEVERITY,
          language: routing.language,
        })
        .catch((error: Error) => ({ delivered: false, error: error.message }));
      for (const claim of claims) {
        if (delivery.delivered) await settleNotification(claim.id, 'sent');
        else await settleNotification(claim.id, 'failed', delivery.error);
      }
      if (delivery.delivered) result.sent += 1;
      else result.failed += 1;
    } catch (error) {
      // One recipient's notice must not stop the others'.
      logger().warn({ err: error, userId: notice.recipientId }, 'credit_warning.notice_failed');
    }
  }
  if (result.sent + result.held + result.failed > 0) logger().info({ ...result }, 'credit_warning.notices');
  return result;
}
