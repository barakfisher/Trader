/**
 * The two notices of a credit outage (D436): OpenRouter started refusing a key
 * for lack of credit, and it answers again. The database is mocked; which
 * outages are owed a notice is SQL, pinned in queries.postgres.test.ts.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { CREDIT_LIMIT_KINDS, UI_LANGUAGES } from '@traders/shared';

const ADMIN = '00000000-0000-0000-0000-000000000001';
const OUTAGE = 'c0000000-0000-0000-0000-000000000001';
// 2026-12-02, 10:00 UTC: noon in Jerusalem.
const NOON = new Date('2026-12-02T10:00:00Z');
// 23:30 UTC: 01:30 in Jerusalem, inside the quiet hours below.
const NIGHT = new Date('2026-12-02T23:30:00Z');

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
    outage_id: OUTAGE,
    key_owner: null as string | null,
    limit_kind: 'key' as const,
    started_at: new Date('2026-12-02T09:45:00Z'),
    ended_at: null as Date | null,
    recipient_id: ADMIN,
    agent_id: 'primary',
    ...overrides,
  };
}

vi.mock('../src/db/queries.js', () => ({
  listCreditOutageNoticesDue: vi.fn(async () => [due()]),
  getOrCreateUserSettings: vi.fn(async () => SETTINGS),
  getUser: vi.fn(async () => ({ id: ADMIN, timezone: 'Asia/Jerusalem', status: 'active' })),
  claimNotification: vi.fn(async () => ({ id: 'n-1' })),
  settleNotification: vi.fn(async () => undefined),
}));

const queries = await import('../src/db/queries.js');
const { messagesFor } = await import('../src/notify/messages.js');
const { CREDIT_NOTICE_SEVERITY, announceCreditOutages, creditNoticeDedupeKey, creditNoticeText } = await import(
  '../src/services/creditOutageNotices.js'
);

const notifier = (delivery: { delivered: boolean; error?: string } = { delivered: true }) => ({
  channel: 'telegram',
  send: vi.fn(async () => delivery),
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('an outage that has started', () => {
  it('is said once, with the key, the limit and the remedy', async () => {
    const channel = notifier();

    const result = await announceCreditOutages(channel, NOON);

    const text = messagesFor('en').creditOutage.started('installation', 'key');
    expect(channel.send).toHaveBeenCalledTimes(1);
    expect(channel.send).toHaveBeenCalledWith({
      userId: ADMIN,
      title: text.headline,
      body: text.explanation,
      severity: CREDIT_NOTICE_SEVERITY,
      language: 'en',
    });
    expect(queries.claimNotification).toHaveBeenCalledWith(
      expect.objectContaining({
        userId: ADMIN,
        agentId: 'primary',
        channel: 'telegram',
        refKind: 'credit_outage',
        refId: OUTAGE,
        route: 'push',
        dedupeKey: creditNoticeDedupeKey('telegram', 'credit_outage', OUTAGE, ADMIN),
      }),
    );
    expect(queries.settleNotification).toHaveBeenCalledWith('n-1', 'sent');
    expect(result).toEqual({ sent: 1, held: 0, failed: 0 });
  });

  it('is held through quiet hours with nothing written, and sent by the first sweep after them', async () => {
    // Once for each sweep, so nothing has to be put back if an assertion fails.
    vi.mocked(queries.getOrCreateUserSettings).mockResolvedValueOnce(QUIET as never).mockResolvedValueOnce(QUIET as never);
    const channel = notifier();

    const held = await announceCreditOutages(channel, NIGHT);

    expect(held).toEqual({ sent: 0, held: 1, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
    // No digest row either: a row would end the asking, and the digest is a day away.
    expect(queries.claimNotification).not.toHaveBeenCalled();

    // 05:15 UTC is 07:15 in Jerusalem: quiet hours ended at 07:00.
    const morning = await announceCreditOutages(channel, new Date('2026-12-03T05:15:00Z'));
    expect(morning.sent).toBe(1);
    expect(channel.send).toHaveBeenCalledTimes(1);
  });

  it('is held while the user is muted', async () => {
    vi.mocked(queries.getOrCreateUserSettings).mockResolvedValueOnce({
      ...SETTINGS,
      muted_until: new Date(NOON.getTime() + 60_000),
    } as never);
    const channel = notifier();
    expect(await announceCreditOutages(channel, NOON)).toEqual({ sent: 0, held: 1, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
  });

  it('is not sent twice: a notice already claimed sends nothing', async () => {
    vi.mocked(queries.claimNotification).mockResolvedValueOnce(null);
    const channel = notifier();
    expect(await announceCreditOutages(channel, NOON)).toEqual({ sent: 0, held: 0, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
  });

  it('records a channel that could not deliver, and does not claim it was sent', async () => {
    const channel = notifier({ delivered: false, error: 'no chat is bound' });
    const result = await announceCreditOutages(channel, NOON);
    expect(queries.settleNotification).toHaveBeenCalledWith('n-1', 'failed', 'no chat is bound');
    expect(result).toEqual({ sent: 0, held: 0, failed: 1 });
  });

  it("tells a user about their own key as theirs, in their language", async () => {
    vi.mocked(queries.listCreditOutageNoticesDue).mockResolvedValueOnce([due({ key_owner: ADMIN, limit_kind: 'account' })]);
    vi.mocked(queries.getOrCreateUserSettings).mockResolvedValueOnce({ ...SETTINGS, language: 'he' } as never);
    const channel = notifier();

    await announceCreditOutages(channel, NOON);

    const text = messagesFor('he').creditOutage.started('own_key', 'account');
    expect(channel.send).toHaveBeenCalledWith(expect.objectContaining({ title: text.headline, body: text.explanation, language: 'he' }));
  });
});

describe('an outage that has ended', () => {
  it('is said once, as its own kind of row', async () => {
    const ended = due({ ended_at: new Date('2026-12-02T09:55:00Z') });
    vi.mocked(queries.listCreditOutageNoticesDue).mockResolvedValueOnce([ended]);
    const channel = notifier();

    await announceCreditOutages(channel, NOON);

    const text = messagesFor('en').creditOutage.ended('installation');
    expect(channel.send).toHaveBeenCalledWith(expect.objectContaining({ title: text.headline, body: text.explanation }));
    expect(queries.claimNotification).toHaveBeenCalledWith(
      expect.objectContaining({
        refKind: 'credit_restored',
        dedupeKey: creditNoticeDedupeKey('telegram', 'credit_restored', OUTAGE, ADMIN),
      }),
    );
  });
});

describe('several notices', () => {
  it("one recipient's failure does not stop the next one's notice", async () => {
    const other = '00000000-0000-0000-0000-000000000002';
    vi.mocked(queries.listCreditOutageNoticesDue).mockResolvedValueOnce([due(), due({ recipient_id: other })]);
    vi.mocked(queries.getOrCreateUserSettings).mockRejectedValueOnce(new Error('database down'));
    const channel = notifier();

    const result = await announceCreditOutages(channel, NOON);

    expect(channel.send).toHaveBeenCalledTimes(1);
    expect(channel.send).toHaveBeenCalledWith(expect.objectContaining({ userId: other }));
    expect(result.sent).toBe(1);
  });

  it('a list that cannot be read sends nothing and never throws', async () => {
    vi.mocked(queries.listCreditOutageNoticesDue).mockRejectedValueOnce(new Error('database down'));
    const channel = notifier();
    expect(await announceCreditOutages(channel, NOON)).toEqual({ sent: 0, held: 0, failed: 0 });
    expect(channel.send).not.toHaveBeenCalled();
  });

  it('two admins told about the installation’s key have rows of their own', () => {
    const other = '00000000-0000-0000-0000-000000000002';
    expect(creditNoticeDedupeKey('telegram', 'credit_outage', OUTAGE, ADMIN)).not.toBe(
      creditNoticeDedupeKey('telegram', 'credit_outage', OUTAGE, other),
    );
  });
});

describe('the words', () => {
  it.each(UI_LANGUAGES.flatMap((language) => CREDIT_LIMIT_KINDS.map((limit) => [language, limit] as const)))(
    'in %s, each key and the %s limit have a sentence of their own',
    (language, limit) => {
      const installation = creditNoticeText(due({ limit_kind: limit }), language);
      const own = creditNoticeText(due({ limit_kind: limit, key_owner: ADMIN }), language);
      expect(installation.explanation).not.toBe(own.explanation);
      for (const other of CREDIT_LIMIT_KINDS.filter((kind) => kind !== limit)) {
        expect(installation.explanation).not.toBe(creditNoticeText(due({ limit_kind: other }), language).explanation);
      }
      // A started outage and an ended one never read the same.
      expect(creditNoticeText(due({ ended_at: NOON }), language).headline).not.toBe(installation.headline);
    },
  );
});
