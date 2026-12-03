/**
 * Credit outages (`llm_credit_outages`, migration 0092, D437): a key OpenRouter
 * is refusing for lack of credit, from its first refused call to the first one
 * answered. The AI service writes the rows, from the calls themselves
 * (`app/llm/credit_outage.py`); here they are read, to show them and to tell
 * the people they concern.
 *
 * **Whom an outage concerns.** `user_id` NULL is the installation's key: every
 * active admin, and nobody else - a user who is not the admin never runs on it
 * (D245) and is not told about it. `user_id` set is that user's own key: that
 * user alone, the admin included when the key is the admin's own (D363).
 */

import type { CreditLimitKind } from '@traders/shared';

import { query } from '../pool.js';

/** How long after an outage ended its "back" notice may still be sent. */
export const RESTORED_NOTICE_DAYS = 7;

export interface OpenCreditOutageRow {
  /** NULL for the installation's key. */
  key_owner: string | null;
  limit_kind: CreditLimitKind;
  started_at: Date;
}

/** The outages open now that concern this user, oldest first. */
export function listOpenCreditOutages(userId: string): Promise<OpenCreditOutageRow[]> {
  return query<OpenCreditOutageRow>(
    `-- agent-blind: an outage is a key's, the user's or the installation's, not an agent's.
     SELECT o.user_id AS key_owner, o.limit_kind, o.started_at
       FROM llm_credit_outages o
       JOIN users u ON u.id = $1
      WHERE o.ended_at IS NULL
        AND (o.user_id = u.id OR (o.user_id IS NULL AND u.role = 'admin'))
      ORDER BY o.started_at, o.id`,
    [userId],
  );
}

export interface CreditOutageNoticeRow {
  outage_id: string;
  key_owner: string | null;
  limit_kind: CreditLimitKind;
  started_at: Date;
  /** Set when the notice due is the one saying the outage ended. */
  ended_at: Date | null;
  /** Who is told, and the agent their notification rows hang on: their primary. */
  recipient_id: string;
  agent_id: string;
}

/**
 * Every notice still owed on `channel`, one row per outage and recipient:
 *
 * - an outage that is **open** and has no "started" row for this recipient;
 * - an outage that **ended** in the last `RESTORED_NOTICE_DAYS`, whose "started"
 *   notice was sent to this recipient and whose "ended" one has no row. One
 *   never told an outage started is not told it ended, and an outage that
 *   ended before its first notice could be sent is never announced at all.
 *
 * A notice has a row once it is claimed, whatever became of the send, so a
 * message that could not be delivered is not tried again every sweep.
 */
export function listCreditOutageNoticesDue(channel: string): Promise<CreditOutageNoticeRow[]> {
  return query<CreditOutageNoticeRow>(
    `-- agent-blind: an outage is a key's; the primary agent only carries the notification row.
     SELECT o.id AS outage_id, o.user_id AS key_owner, o.limit_kind, o.started_at, o.ended_at,
            u.id AS recipient_id, a.id AS agent_id
       FROM llm_credit_outages o
       JOIN users u
         ON u.status = 'active'
        AND (u.id = o.user_id OR (o.user_id IS NULL AND u.role = 'admin'))
       JOIN agents a ON a.user_id = u.id AND a.is_primary
      WHERE (
              o.ended_at IS NULL
              AND NOT EXISTS (
                SELECT 1 FROM notifications n
                 WHERE n.user_id = u.id AND n.channel = $1
                   AND n.ref_kind = 'credit_outage' AND n.ref_id = o.id)
            )
         OR (
              o.ended_at > now() - make_interval(days => $2)
              AND EXISTS (
                SELECT 1 FROM notifications n
                 WHERE n.user_id = u.id AND n.channel = $1 AND n.status = 'sent'
                   AND n.ref_kind = 'credit_outage' AND n.ref_id = o.id)
              AND NOT EXISTS (
                SELECT 1 FROM notifications n
                 WHERE n.user_id = u.id AND n.channel = $1
                   AND n.ref_kind = 'credit_restored' AND n.ref_id = o.id)
            )
      ORDER BY o.started_at, o.id, u.id`,
    [channel, RESTORED_NOTICE_DAYS],
  );
}
