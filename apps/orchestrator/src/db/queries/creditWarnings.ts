/**
 * Credit warnings (`llm_credit_warnings`, migration 0093, D439-D441): a key
 * whose credit the hourly reading found low, one row a key and level, open
 * until a reading shows it topped up. The AI service writes the rows from its
 * readings (`app/llm/credit_watch.py`); here they are read, to show them and to
 * tell the people they concern.
 *
 * **Whom a warning concerns** is whom an outage concerns (`creditOutages.ts`):
 * `user_id` NULL is the installation's key, every active admin's; `user_id` set
 * is that user's own key, theirs alone.
 */

import type { CreditWarningBinding, CreditWarningLevel } from '@traders/shared';

import { query } from '../pool.js';

export interface OpenCreditWarningRow {
  warning_id: string;
  /** NULL for the installation's key. */
  key_owner: string | null;
  level: CreditWarningLevel;
  /** Which limit bound when the warning opened. */
  binding: CreditWarningBinding;
  account_ref: string | null;
  /** The key's latest `ok` reading; null if none survives retention. */
  read_remaining_micro_usd: string | null;
  read_days_left: string | null;
  read_binding: CreditWarningBinding | null;
  read_at: Date | null;
}

/** The warnings open now that concern this user, with each key's latest reading. */
export function listOpenCreditWarnings(userId: string): Promise<OpenCreditWarningRow[]> {
  return query<OpenCreditWarningRow>(
    `-- agent-blind: a warning is a key's, the user's or the installation's, not an agent's.
     SELECT w.id AS warning_id, w.user_id AS key_owner, w.level, w.binding, w.account_ref,
            r.remaining_micro_usd::text AS read_remaining_micro_usd, r.days_left::text AS read_days_left,
            r.binding AS read_binding, r.read_at
       FROM llm_credit_warnings w
       JOIN users u ON u.id = $1
       LEFT JOIN LATERAL (
              SELECT remaining_micro_usd, days_left, binding, read_at
                FROM llm_credit_readings r
               WHERE r.user_id IS NOT DISTINCT FROM w.user_id AND r.outcome = 'ok'
               ORDER BY r.read_at DESC, r.id DESC
               LIMIT 1
            ) r ON true
      WHERE w.closed_at IS NULL
        AND (w.user_id = u.id OR (w.user_id IS NULL AND u.role = 'admin'))
      ORDER BY w.user_id NULLS FIRST, w.level DESC`,
    [userId],
  );
}

export interface CreditWarningNoticeRow {
  warning_id: string;
  key_owner: string | null;
  level: CreditWarningLevel;
  binding: CreditWarningBinding;
  account_ref: string | null;
  /**
   * What is left, and the days at the pace: the key's latest `ok` reading, so a
   * notice held by quiet hours or sent after a partial top-up says what is true
   * when it goes out; the warning's own figures when no reading survives.
   */
  remaining_micro_usd: string;
  days_left: string | null;
  /** Who is told, and the agent their notification rows hang on: their primary. */
  recipient_id: string;
  agent_id: string;
}

/**
 * Every warning notice still owed on `channel`, one row per warning and
 * recipient. Not owed:
 *
 * - a warning with a notification row for this recipient, whatever its send
 *   became, so a message that could not be delivered is not tried every sweep;
 * - a warning while a higher level of the same key is open: that one is said;
 * - a warning bound by an account that this recipient was already told about at
 *   this level through another key on the same account (D441) - the admin's two
 *   keys on one account are one message.
 */
export function listCreditWarningNoticesDue(channel: string): Promise<CreditWarningNoticeRow[]> {
  return query<CreditWarningNoticeRow>(
    `-- agent-blind: a warning is a key's; the primary agent only carries the notification row.
     SELECT w.id AS warning_id, w.user_id AS key_owner, w.level, w.binding, w.account_ref,
            coalesce(r.remaining_micro_usd, w.remaining_micro_usd)::text AS remaining_micro_usd,
            (CASE WHEN r.read_at IS NULL THEN w.days_left ELSE r.days_left END)::text AS days_left,
            u.id AS recipient_id, a.id AS agent_id
       FROM llm_credit_warnings w
       LEFT JOIN LATERAL (
              SELECT remaining_micro_usd, days_left, read_at
                FROM llm_credit_readings r
               WHERE r.user_id IS NOT DISTINCT FROM w.user_id AND r.outcome = 'ok'
               ORDER BY r.read_at DESC, r.id DESC
               LIMIT 1
            ) r ON true
       JOIN users u
         ON u.status = 'active'
        AND (u.id = w.user_id OR (w.user_id IS NULL AND u.role = 'admin'))
       JOIN agents a ON a.user_id = u.id AND a.is_primary
      WHERE w.closed_at IS NULL
        AND NOT EXISTS (
              SELECT 1 FROM notifications n
               WHERE n.user_id = u.id AND n.channel = $1
                 AND n.ref_kind = 'credit_warning' AND n.ref_id = w.id)
        AND NOT EXISTS (
              SELECT 1 FROM llm_credit_warnings h
               WHERE h.user_id IS NOT DISTINCT FROM w.user_id
                 AND h.closed_at IS NULL AND h.level > w.level)
        AND NOT (
              w.binding = 'account' AND w.account_ref IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM notifications n
                  JOIN llm_credit_warnings s ON s.id = n.ref_id
                 WHERE n.user_id = u.id AND n.channel = $1 AND n.ref_kind = 'credit_warning'
                   AND s.closed_at IS NULL AND s.level = w.level
                   AND s.binding = 'account' AND s.account_ref = w.account_ref))
      ORDER BY w.opened_at, w.id, u.id`,
    [channel],
  );
}
