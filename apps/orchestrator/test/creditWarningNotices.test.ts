/**
 * The warning ahead (D440, D441): a key's credit is running low, said once a
 * level. The database is mocked; which warnings are owed a notice is SQL,
 * pinned in queries.postgres.test.ts.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { UI_LANGUAGES } from '@traders/shared';

const ADMIN = '00000000-0000-0000-0000-000000000001';
const WARNING = 'c1000000-0000-0000-0000-000000000001';
const SIBLING = 'c1000000-0000-0000-0000-000000000002';
const ACCOUNT = 'a'.repeat(64);
// 2026-12-03, 10:00 UTC: noon in Jerusalem.
const NOON = new Date('2026-12-03T10:00:00Z');
// 23:30 UTC: 01:30 in Jerusalem, inside the quiet hours below.
const NIGHT = new Date('2026-12-03T23:30:00Z');

const SETTINGS = {
  language: 'en',
  notify_severity: 'high',
  quiet_hours_start: null as string | null,
  quiet_hours_end: null as string | null,
  muted_until: null as Date | null,
};
const QUIET = { ...SETTINGS, quiet_hours_start: '23:00', quiet_hours_end: '07:00' };

function due(overrides: Record<string, unknown> = {}) {
  return {
    warning_id: WARNING,
    key_owner: null as string | null,
    level: 1 as 1 | 2,
    binding: 'account' as 'account' | 'key',
    account_ref: ACCOUNT as string | null,
    remaining_micro_usd: '4900000',
    days_left: '14.67' as string | null,
    recipient_id: ADMIN,
    agent_id: 'primary',
    ...overrides,
  };
}

vi.mock('../src/db/queries.js', () => ({
  listCreditWarningNoticesDue: vi.fn(async () => [due()]),
  getOrCreateUserSettings: vi.fn(async () => SETTINGS),
  getUser: vi.fn(async () => ({ id: ADMIN, timezone: 'Asia/Jerusalem', status: 'active' })),
  claimNotification: vi.fn(async () => ({ id: 'n-1' })),
  settleNotification: vi.fn(async () => undefined),
}));

const queries = await import('../src/db/queries.js');
const { messagesFor } = await import('../src/notify/messages.js');
const { CREDIT_NOTICE_SEVERITY } = await import('../src/services/creditOutageNotices.js');
const { announceCreditWarnings, creditWarningDedupeKey, creditWarningText, groupCreditWarningNotices } = await import(
  '../src/services/creditWarningNotices.js'
);

const notifier = (delivery: { delivered: boolean; error?: string } = { delivered: true }) => ({
  channel: 'telegram',
  send: vi.fn(async () => delivery),
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('a warning', () => {
  it('is said once, with the key, what is left, the limit, the days and the remedy', async () => {
    const channel = notifier();

    const result = await announceCreditWarnings(channel, NOON);

    const text = messagesFor('en').creditWarning(1, 'installation', 'account', '$4.90', '14.7');
    expect(channel.send).toHaveBeenCalledWith({
      userId: ADMIN,
      title: text.headline,
      body: text.explanation,
      severity: CREDIT_NOTICE_SEVERITY,
      language: 'en',
    });
    expect(queries.claimNotification).toHaveBeenCalledWith(
      expect.objectContaining({
        refKind: 'credit_warning',
        refId: WARNING,
        dedupeKey: creditWarningDedupeKey('telegram', WARNING, ADMIN),
      }),
    );
    expect(queries.settleNotification).toHaveBeenCalledWith('n-1', 'sent');
    expect(result).toEqual({ sent: 1, held: 0, failed: 0 });
  });

  it('is held through quiet hours with nothing written, and sent by the first sweep after them', async () => {
    vi.mocked(queries.getOrCreateUserSettings).mockResolvedValueOnce(QUIET as never).mockResolvedValueOnce(QUIET as never);
    const channel = notifier();

    expect(await announceCreditWarnings(channel, NIGHT)).toEqual({ sent: 0, held: 1, failed: 0 });
    expect(queries.claimNotification).not.toHaveBeenCalled();

    // 05:15 UTC is 07:15 in Jerusalem: quiet hours ended at 07:00.
    expect((await announceCreditWarnings(channel, new Date('2026-12-04T05:15:00Z'))).sent).toBe(1);
  });

  it('is held while the user is muted', async () => {
    vi.mocked(queries.getOrCreateUserSettings).mockResolvedValueOnce({
      ...SETTINGS,
      muted_until: new Date(NOON.getTime() + 60_000),
    } as never);
    const channel = notifier();
    expect(await announceCreditWarnings(channel, NOON)).toEqual({ sent: 0, held: 1, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
    // Nothing written either: a row would end the asking, and the mute's end is when it goes.
    expect(queries.claimNotification).not.toHaveBeenCalled();
  });

  it('is not sent twice: a warning already claimed sends nothing', async () => {
    vi.mocked(queries.claimNotification).mockResolvedValueOnce(null);
    const channel = notifier();
    expect(await announceCreditWarnings(channel, NOON)).toEqual({ sent: 0, held: 0, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
  });

  it('records a channel that could not deliver, and does not claim it was sent', async () => {
    const channel = notifier({ delivered: false, error: 'no chat is bound' });
    expect(await announceCreditWarnings(channel, NOON)).toEqual({ sent: 0, held: 0, failed: 1 });
    expect(queries.settleNotification).toHaveBeenCalledWith('n-1', 'failed', 'no chat is bound');
  });

  it('a list that cannot be read sends nothing and never throws', async () => {
    vi.mocked(queries.listCreditWarningNoticesDue).mockRejectedValueOnce(new Error('database down'));
    const channel = notifier();
    expect(await announceCreditWarnings(channel, NOON)).toEqual({ sent: 0, held: 0, failed: 0 });
  });
});

describe("the admin's two keys on one account (D441)", () => {
  const both = [due(), due({ warning_id: SIBLING, key_owner: ADMIN })];

  it('are one message, about both keys, and both are claimed', async () => {
    vi.mocked(queries.listCreditWarningNoticesDue).mockResolvedValueOnce(both);
    const channel = notifier();

    await announceCreditWarnings(channel, NOON);

    expect(channel.send).toHaveBeenCalledTimes(1);
    const text = messagesFor('en').creditWarning(1, 'both', 'account', '$4.90', '14.7');
    expect(channel.send).toHaveBeenCalledWith(expect.objectContaining({ body: text.explanation }));
    expect(queries.claimNotification).toHaveBeenCalledTimes(2);
    expect(queries.claimNotification).toHaveBeenCalledWith(expect.objectContaining({ refId: SIBLING }));
    expect(queries.settleNotification).toHaveBeenCalledTimes(2);
  });

  it('are two messages when one is bound by its key', () => {
    expect(groupCreditWarningNotices([due(), due({ warning_id: SIBLING, key_owner: ADMIN, binding: 'key' })])).toHaveLength(2);
  });

  it('are two messages on two accounts, or at two levels', () => {
    expect(groupCreditWarningNotices([due(), due({ warning_id: SIBLING, key_owner: ADMIN, account_ref: 'b'.repeat(64) })])).toHaveLength(2);
    expect(groupCreditWarningNotices([due(), due({ warning_id: SIBLING, key_owner: ADMIN, level: 2 })])).toHaveLength(2);
  });

  it('a key that names no account is its own', () => {
    expect(groupCreditWarningNotices([due({ account_ref: null }), due({ warning_id: SIBLING, key_owner: ADMIN, account_ref: null })])).toHaveLength(2);
  });
});

describe('the words', () => {
  const notice = (overrides: Record<string, unknown> = {}) => groupCreditWarningNotices([due(overrides)])[0]!;

  it.each(UI_LANGUAGES)('in %s, each level, key and limit reads differently', (language) => {
    const base = creditWarningText(notice(), language);
    expect(creditWarningText(notice({ level: 2 }), language).headline).not.toBe(base.headline);
    expect(creditWarningText(notice({ key_owner: ADMIN }), language).explanation).not.toBe(base.explanation);
    expect(creditWarningText(notice({ binding: 'key' }), language).explanation).not.toBe(base.explanation);
    // No spend: the days are left out rather than said as infinite or zero.
    expect(creditWarningText(notice({ days_left: null }), language).explanation).not.toBe(base.explanation);
  });

  it('says what is left to the cent, and never less than nothing', () => {
    expect(creditWarningText(notice({ remaining_micro_usd: '7195248' }), 'en').explanation).toContain('$7.20');
    expect(creditWarningText(notice({ remaining_micro_usd: '-5000' }), 'en').explanation).toContain('$0.00');
  });
});
