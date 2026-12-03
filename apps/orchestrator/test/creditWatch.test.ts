/**
 * How the hourly credit reading's run ends (D439): unreadable is degraded, not
 * fine; no key to read is a configuration, not a failure.
 */

import { describe, expect, it } from 'vitest';

import { creditWatchOutcome } from '../src/services/creditWatch.js';

const NOTICES = { sent: 0, held: 0, failed: 0 };
const ANSWER = { status: 'done' as const, reason: null, keys: 2, read: 2, unreadable: 0, opened: 0, closed: 0, deleted: 0 };

describe('the credit reading run', () => {
  it('is ok when every key was read', () => {
    expect(creditWatchOutcome(ANSWER, NOTICES).status).toBe('ok');
  });

  it('is degraded when OpenRouter could not be read for a key', () => {
    const outcome = creditWatchOutcome({ ...ANSWER, read: 1, unreadable: 1 }, NOTICES);
    expect(outcome.status).toBe('degraded');
    expect(outcome.result).toMatchObject({ unreadable: 1 });
  });

  it('is skipped, with the reason, when there is no OpenRouter key to read', () => {
    const outcome = creditWatchOutcome(
      { ...ANSWER, status: 'unavailable', reason: 'no OpenRouter key to read', keys: 0, read: 0 },
      NOTICES,
    );
    expect(outcome).toMatchObject({ status: 'skipped', result: { reason: 'no OpenRouter key to read' } });
  });
});
