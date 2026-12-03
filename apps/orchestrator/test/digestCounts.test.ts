/**
 * What the daily digest counts (D298, D445): a scan that gave up and a research
 * run that stopped are two notices of their own, never findings, and neither is
 * counted as the other. The database is mocked; the notifier records.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const USER = { id: '00000000-0000-0000-0000-000000000001', email: null, base_currency: 'USD', timezone: 'UTC', status: 'active' };
const SETTINGS = { language: 'en', notify_severity: 'high', quiet_hours_start: null, quiet_hours_end: null, muted_until: null };

let pending: { id: string; ref_kind: string; ref_id: string; reason: string }[] = [];

vi.mock('../src/db/pool.js', () => ({
  queryOne: vi.fn(async () => null),
  query: vi.fn(async () => []),
  transaction: vi.fn(async (fn: (client: unknown) => Promise<unknown>) => fn({})),
  initPool: vi.fn(),
  getPool: vi.fn(),
  closePool: vi.fn(),
}));

vi.mock('../src/db/queries.js', () => ({
  listPendingDigest: vi.fn(async () => pending),
  getOrCreateUserSettings: vi.fn(async () => SETTINGS),
  listNarrationTransitions: vi.fn(async () => []),
  settleNotification: vi.fn(async () => undefined),
  claimNotification: vi.fn(async () => ({ id: 'n-1' })),
}));

const { sendDigest } = await import('../src/services/notifications.js');
const { messagesFor } = await import('../src/notify/messages.js');

const entry = (id: string, refKind: string) => ({ id, ref_kind: refKind, ref_id: `ref-${id}`, reason: 'quiet_hours' });

function recorder() {
  return { channel: 'telegram', send: vi.fn(async (_message: { title: string; body: string }) => ({ delivered: true })) };
}

beforeEach(() => {
  vi.clearAllMocks();
  pending = [];
});

describe('the digest', () => {
  it('counts scans that gave up and research that stopped apart, and neither as a finding', async () => {
    pending = [entry('1', 'observation'), entry('2', 'run'), entry('3', 'run'), entry('4', 'research')];
    const channel = recorder();

    await sendDigest(USER as never, channel as never);

    const messages = messagesFor('en');
    const sent = channel.send.mock.calls[0]![0];
    expect(sent.title).toBe(messages.digest.title(1, false, 0, 2, 0, 1));
    expect(sent.body).toContain(messages.scheduledScans.digestLine(2));
    expect(sent.body).toContain(messages.scheduledResearch.digestLine(1));
    // One finding, held in quiet hours: the notices are not in its count.
    expect(sent.body).toContain(messages.digest.reasonLine(1, messages.digest.reasons.quiet_hours));
  });

  it('says no scan gave up when only research stopped', async () => {
    pending = [entry('1', 'research'), entry('2', 'research')];
    const channel = recorder();

    await sendDigest(USER as never, channel as never);

    const messages = messagesFor('en');
    const sent = channel.send.mock.calls[0]![0];
    expect(sent.title).toBe(messages.digest.title(0, false, 0, 0, 0, 2));
    expect(sent.body).not.toContain(messages.scheduledScans.digestLine(2));
    expect(sent.body).toBe(messages.scheduledResearch.digestLine(2));
  });
});
