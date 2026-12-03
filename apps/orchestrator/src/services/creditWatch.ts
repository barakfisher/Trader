/**
 * The hourly credit reading (D439-D441): the AI service reads every key's
 * credit from OpenRouter and keeps the warnings true; this records how the run
 * went and then says any warning owed.
 *
 * The installation's work, under no user (D238), on an hourly key.
 *
 * How the run ends:
 * - `ok`: every key was read.
 * - `degraded`: OpenRouter could not be read for some key. Nothing was opened or
 *   closed from that key (the user's edge states: unreadable is neither a
 *   warning nor "all fine"), and the Admin page says when the read failed.
 * - `skipped`: there is no OpenRouter key to read - a configuration.
 * An AI service that does not answer throws, and the run is `failed`; the next
 * hour asks again.
 */

import type { AiClient, CreditWatchResponse } from '@traders/shared/ai';

import type { Notifier } from '../notify/notifier.js';
import { announceCreditWarnings, type CreditWarningNoticesResult } from './creditWarningNotices.js';

export const CREDIT_WATCH_KIND = 'credit_watch';

export interface CreditWatchOutcome {
  status: 'ok' | 'degraded' | 'skipped';
  result: Record<string, unknown>;
}

export function creditWatchOutcome(answer: CreditWatchResponse, notices: CreditWarningNoticesResult): CreditWatchOutcome {
  const result = {
    keys: answer.keys,
    read: answer.read,
    unreadable: answer.unreadable,
    opened: answer.opened,
    closed: answer.closed,
    deleted: answer.deleted,
    notices,
  };
  if (answer.status === 'unavailable') {
    return { status: 'skipped', result: { ...result, reason: answer.reason ?? 'no OpenRouter key to read' } };
  }
  return { status: answer.unreadable > 0 ? 'degraded' : 'ok', result };
}

export async function runCreditWatch(
  ai: Pick<AiClient, 'creditWatch'>,
  notifier: Notifier,
  requestId?: string,
): Promise<CreditWatchOutcome> {
  const answer = await ai.creditWatch(requestId);
  // After the reading, so a warning it opened is said this hour, not at the next sweep.
  const notices = await announceCreditWarnings(notifier);
  return creditWatchOutcome(answer, notices);
}
