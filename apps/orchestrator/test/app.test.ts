/**
 * HTTP-level tests for the API surface: auth gating, the CSRF origin check, the
 * single error shape and the internal-route key. The database layer is mocked so
 * these run with no infrastructure; valuation itself is covered separately in
 * valuation.test.ts.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { SnapshotsResponse } from '@traders/shared';
import { ACTIVE_SESSION, sessionCookie } from './session.js';

const USER = {
  ...ACTIVE_SESSION,
  id: '00000000-0000-0000-0000-000000000001',
  email: null,
  base_currency: 'USD',
  timezone: 'Asia/Jerusalem',
};

const holdingRow = {
  id: 'holding-1',
  user_id: USER.id,
  instrument_id: 'instrument-1',
  quantity: '10',
  cost_basis_minor: '18540',
  currency: 'USD',
  opened_at: null,
  notes: null,
  symbol: 'AAPL',
  name: 'Apple Inc.',
  asset_class: 'equity',
  exchange: 'TEST',
  instrument_currency: 'USD',
};

vi.mock('../src/db/pool.js', () => ({
  queryOne: vi.fn(async () => ({ ok: 1 })),
  query: vi.fn(async () => []),
  transaction: vi.fn(async (fn: (client: unknown) => Promise<unknown>) => fn({})),
  initPool: vi.fn(),
  getPool: vi.fn(),
  closePool: vi.fn(),
}));

vi.mock('../src/db/queries.js', () => ({
  primaryAgentId: vi.fn(async () => '90000000-0000-0000-0000-000000000001'),
  getSessionUser: vi.fn(async (userId: string) => (await import('./session.js')).mockedSessionUser(userId)),
  getUser: vi.fn(async () => USER),
  // Proposal episodes (decision 92): none open, every claim succeeds.
  listOpenEpisodes: vi.fn(async () => []),
  claimEpisode: vi.fn(async () => 'episode-1'),
  closeEpisodes: vi.fn(async () => 0),
  listHoldings: vi.fn(async () => [holdingRow]),
  listSnapshots: vi.fn(async () => []),
  recordQuotes: vi.fn(async () => undefined),
  getHolding: vi.fn(async () => holdingRow),
  upsertInstrument: vi.fn(async () => ({ id: 'instrument-1', symbol: 'AAPL' })),
  upsertHolding: vi.fn(async () => ({ id: 'holding-1', inserted: true })),
  updateHolding: vi.fn(async () => holdingRow),
  deleteHolding: vi.fn(async () => true),
  deleteAllHoldings: vi.fn(async () => 0),
  upsertSnapshot: vi.fn(async () => undefined),
  claimRun: vi.fn(),
  finishRun: vi.fn(async () => undefined),
  hasAcceptedLegalVersion: vi.fn(async () => false),
  // No run today and no snapshot ever loaded: a scheduled rescreen is due.
  runKeyExists: vi.fn(async () => false),
  getLatestUniverseLoad: vi.fn(async () => null),
  listRuns: vi.fn(async () => []),
  insertObservations: vi.fn(async () => ({ created: 0, suppressed: 0, inserted: [] })),
  getOrCreateUserSettings: vi.fn(async () => ({
    proposal_severity: 'high',
    proposal_ttl_hours: 24,
    notify_severity: 'high',
    quiet_hours_start: '22:00',
    quiet_hours_end: '07:00',
    muted_until: null,
  })),
  createProposals: vi.fn(async () => []),
  listObservations: vi.fn(async () => []),
  countObservations: vi.fn(async () => 0),
  listRecentDedupeKeys: vi.fn(async () => []),
  listOpenFindingEpisodes: vi.fn(async () => []),
  recordFindingEpisode: vi.fn(async () => undefined),
  closeFindingEpisodes: vi.fn(async () => 0),
  listTargetWeights: vi.fn(async () => []),
  findInstrumentsBySymbols: vi.fn(async () => []),
  listInstrumentsWithoutName: vi.fn(async () => []),
  listActiveUsersAnalysedInstruments: vi.fn(async () => [
    { id: 'instrument-1', symbol: 'AAPL', name: 'Apple Inc.', asset_class: 'equity' },
  ]),
  listActiveUsersTradedInstruments: vi.fn(async () => []),
  listActiveUserIds: vi.fn(async () => [USER.id]),
  setInstrumentName: vi.fn(async () => true),
  replaceTargetWeights: vi.fn(async () => 0),
  transaction: vi.fn(async (fn: (client: unknown) => Promise<unknown>) => fn({})),
  recordOpsEvent: vi.fn(async () => undefined),
  hasDueOpenApprovals: vi.fn(async () => false),
  listDueOpenApprovals: vi.fn(async () => []),
  listCreditOutageNoticesDue: vi.fn(async () => []),
  listCreditWarningNoticesDue: vi.fn(async () => []),
  // An empty sweep: nothing to supersede, expire or announce.
  listLatestResearchViews: vi.fn(async () => []),
  listSupersededResearchProposals: vi.fn(async () => []),
  listSupersededAssistantProposals: vi.fn(async () => []),
  listProposalsToExpire: vi.fn(async () => []),
  listHeldTradeProposals: vi.fn(async () => []),
}));

const { loadConfig, resetConfigForTests } = await import('../src/config.js');
const { createApp } = await import('../src/http/app.js');

const fakeAi = await import('./fakeAi.js');
const { createFakeAi } = fakeAi;
const queries = await import('../src/db/queries.js');
const pool = await import('../src/db/pool.js');
const { LEGAL_NOT_ACCEPTED } = await import('../src/services/accountHold.js');

/** One claim succeeds, every later claim of the same key is refused - which is
 *  what the runs table does, without needing a database in this suite. */
function stubRunClaims() {
  const claimed = new Set<string>();
  vi.mocked(queries.claimRun).mockImplementation(async ({ runKey }) => {
    if (claimed.has(runKey)) {
      return { claimed: false, runId: null, existingStatus: 'ok' };
    }
    claimed.add(runKey);
    return { claimed: true, runId: `run-${claimed.size}` };
  });
}

const ENV = {
  APP_ENV: 'test',
  LOG_LEVEL: 'error',
  SESSION_SECRET: 'test-session-secret-value',
  DATABASE_URL: 'postgresql://user:pass@localhost:5432/db',
  AI_SERVICE_URL: 'http://ai-service:8000',
  INTERNAL_API_KEY: 'internal-test-key',
  ALLOWED_ORIGINS: 'http://localhost:5173',
} as unknown as NodeJS.ProcessEnv;

const ORIGIN = { origin: 'http://localhost:5173', 'content-type': 'application/json' };

let scanStats: Record<string, unknown> = {};

function buildApp() {
  resetConfigForTests();
  return createApp(loadConfig(ENV), createFakeAi({ scanStats }));
}

describe('API', () => {
  let app: ReturnType<typeof buildApp>;

  beforeEach(() => {
    vi.clearAllMocks();
    stubRunClaims();
    scanStats = {};
    app = buildApp();
  });

  it('serves liveness without a session', async () => {
    const response = await app.request('/healthz');
    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({ status: 'ok', service: 'orchestrator' });
  });

  it('stays ready when only the AI service is down, and says so in the body', async () => {
    const ai = createFakeAi();
    ai.health = async () => {
      throw new Error('connect ECONNREFUSED');
    };
    resetConfigForTests();
    const response = await createApp(loadConfig(ENV), ai).request('/readyz');
    expect(response.status).toBe(200);
    expect(await response.json()).toMatchObject({
      status: 'degraded',
      checks: { postgres: 'ok', aiService: 'error: connect ECONNREFUSED' },
    });
  });

  it("names no failure's detail in production, where anyone can ask (D347)", async () => {
    const ai = createFakeAi();
    ai.health = async () => {
      throw new Error('connect ECONNREFUSED ai-service:8000');
    };
    vi.mocked(pool.queryOne).mockRejectedValueOnce(new Error('password authentication failed for user "traders_app"'));
    resetConfigForTests();
    const production = loadConfig({ ...ENV, APP_ENV: 'production', ALLOWED_ORIGINS: 'https://traders.example' } as NodeJS.ProcessEnv);
    const response = await createApp(production, ai).request('/readyz');
    expect(response.status).toBe(503);
    const body = await response.json();
    expect(body.checks).toMatchObject({ postgres: 'error', aiService: 'error' });
    expect(JSON.stringify(body)).not.toMatch(/traders_app|ai-service|ECONNREFUSED/);
    resetConfigForTests();
  });

  it('is not ready without its database', async () => {
    vi.mocked(pool.queryOne).mockRejectedValueOnce(new Error('connection refused'));
    const response = await app.request('/readyz');
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ status: 'degraded' });
  });

  it('rejects an unauthenticated portfolio read', async () => {
    const response = await app.request('/portfolio');
    expect(response.status).toBe(401);
    expect(await response.json()).toMatchObject({ error: 'unauthorized' });
  });

  it('puts every route behind a session, except the ones that must be public', async () => {
    // The gate is a prefix list, so a new route is public unless someone adds
    // its prefix - which is how /agents nearly shipped readable by anyone. This
    // walks every route Hono registered, so the next one fails here instead.
    const PUBLIC = new Set([
      '/healthz',
      '/readyz',
      '/auth/login',
      '/auth/logout',
      '/auth/session',
      // Asking to join is done signed out, by definition (D156), and so are
      // opening its link and asking for a new one (D259, D306).
      '/auth/signup',
      '/auth/verify',
      '/auth/verify/resend',
      // A forgotten password is, by definition, asked about signed out (D260).
      '/auth/reset/request',
      '/auth/reset',
      // Signing in through Google starts and ends signed out (D262);
      // the callback proves itself with the state cookie, not a session.
      '/auth/oauth/providers',
      '/auth/oauth/:provider/start',
      '/auth/oauth/:provider/callback',
      // Telegram calls it; it proves itself with the secret header instead.
      '/telegram/webhook',
    ]);
    const routes = app.routes.filter(
      (route) => route.method !== 'ALL' && !PUBLIC.has(route.path) && !route.path.includes('*'),
    );
    expect(routes.length).toBeGreaterThan(40);
    const open: string[] = [];
    for (const route of routes) {
      const path = route.path.replace(/:[^/]+/g, '00000000-0000-0000-0000-0000000000ff');
      const response = await app.request(path, { method: route.method, headers: ORIGIN });
      if (response.status !== 401) open.push(`${route.method} ${route.path} -> ${response.status}`);
    }
    expect(open).toEqual([]);
  });

  // Signing in itself - the cookie's flags, wrong passwords, the session
  // version - is authApi.test.ts.

  it('returns a valued portfolio for an authenticated session', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/portfolio', { headers: { cookie } });
    expect(response.status).toBe(200);
    const body = (await response.json()) as { summary: { totalValueMinor: number }; holdings: unknown[] };
    expect(body.summary.totalValueMinor).toBe(232140);
    expect(body.holdings).toHaveLength(1);
  });

  it('reports snapshot completeness on the equity curve', async () => {
    const { listSnapshots } = await import('../src/db/queries.js');
    vi.mocked(listSnapshots).mockResolvedValueOnce([
      {
        as_of: '2026-09-14',
        total_minor: '6785800',
        cost_minor: '5000000',
        currency: 'USD',
        holdings_count: 10,
        priced_count: 9,
        degraded: true,
      },
    ] as never);

    const cookie = sessionCookie();
    const response = await app.request('/portfolio/snapshots', { headers: { cookie } });
    expect(response.status).toBe(200);
    const body = (await response.json()) as SnapshotsResponse;
    // A client charting this point has to be able to see that it is incomplete.
    expect(body.snapshots[0]).toEqual({
      asOf: '2026-09-14',
      totalMinor: 6785800,
      costMinor: 5000000,
      currency: 'USD',
      holdingsCount: 10,
      pricedCount: 9,
      degraded: true,
    });
  });

  it('blocks a state-changing request from an unknown origin', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/holdings', {
      method: 'POST',
      headers: { cookie, origin: 'https://evil.example', 'content-type': 'application/json' },
      body: JSON.stringify({ symbol: 'AAPL', quantity: '1' }),
    });
    expect(response.status).toBe(403);
    expect(await response.json()).toMatchObject({ error: 'bad_origin' });
  });

  it('blocks a state-changing request that carries no Origin at all (D256)', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/holdings', {
      method: 'POST',
      headers: { cookie, 'content-type': 'application/json' },
      body: JSON.stringify({ symbol: 'AAPL', quantity: '1' }),
    });
    expect(response.status).toBe(403);
    expect(await response.json()).toMatchObject({ error: 'missing_origin' });
  });

  it('lets the two callers that are not browsers write without an Origin - they prove themselves with a secret', async () => {
    // Past the Origin check, each meets its own secret check instead: 401 or
    // 403 for a missing key, never `missing_origin`.
    for (const path of ['/internal/runs', '/telegram/webhook']) {
      const response = await app.request(path, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: '{}',
      });
      expect((await response.json()) as { error?: string }, path).not.toMatchObject({ error: 'missing_origin' });
    }
  });

  it('rejects a holding whose symbol no provider can price', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/holdings', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ symbol: 'NOSUCH', quantity: '1' }),
    });
    expect(response.status).toBe(422);
    expect(await response.json()).toMatchObject({ error: 'unresolved_symbol' });
  });

  it('records a holding the universe does not hold as a gap, and still adds it', async () => {
    resetConfigForTests();
    const outside = createApp(
      loadConfig(ENV),
      createFakeAi({ outsideUniverse: { 'SAP.DE': 'exchange' } }),
    );
    const cookie = sessionCookie();
    const response = await outside.request('/holdings', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ symbol: 'SAP.DE', quantity: '1' }),
    });
    expect(response.status).toBe(201);
    expect(queries.recordOpsEvent).toHaveBeenCalledWith({
      kind: 'universe_gap_missing_ticker',
      userId: USER.id,
      detail: {
        symbol: 'SAP.DE',
        source: 'holding',
        gap: 'outside_screen',
        rule: 'exchange',
        assetClass: 'equity',
        exchange: 'TEST',
      },
      dedupeKey: expect.stringMatching(/^missing_ticker:.+:SAP\.DE:\d{4}-\d{2}-\d{2}$/),
    });
  });

  it('adds the holding even when the gap cannot be recorded', async () => {
    vi.mocked(queries.recordOpsEvent).mockRejectedValueOnce(new Error('connection lost'));
    resetConfigForTests();
    const outside = createApp(loadConfig(ENV), createFakeAi({ outsideUniverse: { 'SAP.DE': null } }));
    const cookie = sessionCookie();
    const response = await outside.request('/holdings', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ symbol: 'SAP.DE', quantity: '1' }),
    });
    expect(response.status).toBe(201);
  });

  it('records nothing for a symbol the universe holds', async () => {
    const cookie = sessionCookie();
    await app.request('/holdings', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ symbol: 'AAPL', quantity: '1' }),
    });
    expect(queries.recordOpsEvent).not.toHaveBeenCalled();
  });

  it('validates the holding payload', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/holdings', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ symbol: 'AAPL', quantity: 'ten' }),
    });
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ error: 'invalid_body' });
  });

  it("reads a cost sent without a currency at the holding's own exponent", async () => {
    vi.mocked(queries.getHolding).mockResolvedValueOnce({
      ...holdingRow,
      currency: 'JPY',
    } as unknown as Awaited<ReturnType<typeof queries.getHolding>>);
    const cookie = sessionCookie();
    const response = await app.request('/holdings/holding-1', {
      method: 'PATCH',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ costBasis: '1500' }),
    });
    expect(response.status).toBe(200);
    // 1500 yen, not 150000: JPY has no minor unit.
    expect(queries.updateHolding).toHaveBeenLastCalledWith(USER.id, '90000000-0000-0000-0000-000000000001', 'holding-1', {
      costBasisMinor: 1500,
    });
  });

  it('reads a cost sent with a currency at that currency', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/holdings/holding-1', {
      method: 'PATCH',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ quantity: '12', costBasis: '185.40', currency: 'usd' }),
    });
    expect(response.status).toBe(200);
    expect(queries.updateHolding).toHaveBeenLastCalledWith(USER.id, '90000000-0000-0000-0000-000000000001', 'holding-1', {
      quantity: '12',
      currency: 'USD',
      costBasisMinor: 18540,
    });
  });

  it('previews an import without writing anything', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/imports/preview', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({
        filename: 'p.csv',
        content: 'symbol,quantity,cost_basis\nAAPL,10,185.40\nNOSUCH,5,1.00\n',
      }),
    });
    expect(response.status).toBe(201);
    const body = (await response.json()) as { counts: Record<string, number>; previewId: string };
    expect(body.counts).toMatchObject({ ok: 1, unresolved: 1 });
    expect(body.previewId).toBeTruthy();
    // The symbol nothing could price is a gap; AAPL, a member, is not.
    expect(queries.recordOpsEvent).toHaveBeenCalledTimes(1);
    expect(vi.mocked(queries.recordOpsEvent).mock.calls[0]![0]).toMatchObject({
      kind: 'universe_gap_missing_ticker',
      detail: { symbol: 'NOSUCH', source: 'import', gap: 'unpriced' },
    });
  });

  it('rejects an unparseable import as a whole', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/imports/preview', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({ filename: 'p.json', content: '{not json' }),
    });
    expect(response.status).toBe(422);
    expect(await response.json()).toMatchObject({ error: 'unparseable_file' });
  });

  it('refuses a commit for an expired or unknown preview', async () => {
    const cookie = sessionCookie();
    const response = await app.request('/imports/commit', {
      method: 'POST',
      headers: { ...ORIGIN, cookie },
      body: JSON.stringify({
        previewId: '11111111-1111-1111-1111-111111111111',
        mode: 'merge',
        lines: [2],
      }),
    });
    expect(response.status).toBe(404);
  });

  it('requires the internal key on scheduled-run triggers', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ kind: 'snapshot', userId: USER.id }),
    });
    expect(response.status).toBe(401);
  });

  it('refuses a wrong internal key, of the same length or another', async () => {
    const right = loadConfig(ENV).INTERNAL_API_KEY;
    for (const key of [`${right.slice(0, -1)}#`, right.slice(1), `${right}-and-more`]) {
      const response = await app.request('/internal/runs', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'x-internal-key': key },
        body: JSON.stringify({ kind: 'snapshot', userId: USER.id }),
      });
      expect(response.status, key).toBe(401);
    }
  });

  it('records the run and its outcome in the runs table', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot', userId: USER.id, trigger: 'test' }),
    });
    expect(response.status).toBe(200);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({ kind: 'snapshot', trigger: 'test' }),
    );
    expect(queries.finishRun).toHaveBeenCalledWith('run-1', 'ok', expect.anything());
  });

  it('marks a run failed rather than leaving the key claimed', async () => {
    // A claimed key that is never resolved blocks every later attempt until the
    // stale-claim window elapses, so a thrown error must still close the run.
    vi.mocked(queries.listHoldings).mockRejectedValueOnce(new Error('database is down'));
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot', userId: USER.id }),
    });
    expect(response.status).toBe(500);
    expect(queries.finishRun).toHaveBeenCalledWith('run-1', 'failed', expect.anything());
  });

  it("retries a failed backfill within its day, and no other day's kind (decision 150)", async () => {
    // The backfill's key is daily, so a failed claim that stayed failed meant
    // no closes until tomorrow; the next hourly ask must be able to take it.
    const post = (kind: string) =>
      app.request('/internal/runs', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
        body: JSON.stringify(kind === 'backfill' ? { kind } : { kind, userId: USER.id }),
      });
    await post('backfill');
    expect(queries.claimRun).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: 'backfill', retryFailed: true }),
    );
    await post('daily_digest');
    expect(queries.claimRun).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: 'daily_digest', retryFailed: false }),
    );
  });

  it("holds a user's work until the current terms are accepted, but still takes the snapshot (D320)", async () => {
    const held = createApp(
      loadConfig(ENV),
      createFakeAi(),
      undefined,
      null,
      undefined,
      undefined,
      undefined,
      '2026-11-01',
    );
    const post = (kind: string) =>
      held.request('/internal/runs', {
        method: 'POST',
        headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
        body: JSON.stringify({ kind, userId: USER.id }),
      });
    for (const kind of ['daily_digest', 'portfolio_scan']) {
      vi.mocked(queries.finishRun).mockClear();
      expect(await (await post(kind)).json(), kind).toMatchObject({ status: 'skipped', result: { reason: LEGAL_NOT_ACCEPTED } });
    }
    expect(queries.listHoldings).not.toHaveBeenCalled();
    expect(queries.hasAcceptedLegalVersion).toHaveBeenCalledWith(USER.id, '2026-11-01');
    const snapshot = await (await post('snapshot')).json();
    expect(snapshot.result?.reason).not.toBe(LEGAL_NOT_ACCEPTED);
  });

  it("refuses a user's kind that names no user, instead of running it as the first account (D161)", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot' }),
    });
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ error: 'no_user' });
    expect(queries.claimRun).not.toHaveBeenCalled();
  });

  it("refuses a user for the installation's work (D238)", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'news_collect', userId: USER.id }),
    });
    expect(response.status).toBe(400);
    expect(await response.json()).toMatchObject({ error: 'installation_kind' });
  });

  it('runs news collection once, as the installation, over every active user\'s instruments (D238)', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'news_collect' }),
    });
    expect(response.status).toBe(200);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({ userId: null, agentId: null, runKey: expect.stringMatching(/^news_collect:installation:/) }),
    );
    expect(queries.listActiveUsersAnalysedInstruments).toHaveBeenCalled();
  });

  it('asks at every proposal sweep which credit notices are owed, so a held one goes out (D437)', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'proposal_sweep', trigger: 'scheduler' }),
    });
    // The sweep is the only thing that sends a notice quiet hours held, and one
    // for an outage met by Ask, a manual scan or research.
    expect(await response.json()).toMatchObject({
      status: 'ok',
      result: { creditNotices: { sent: 0, held: 0, failed: 0 } },
    });
    expect(queries.listCreditOutageNoticesDue).toHaveBeenCalledTimes(1);
    // A warning that credit is running low, held by quiet hours, goes out the same way (D440).
    expect(queries.listCreditWarningNoticesDue).toHaveBeenCalledTimes(1);
  });

  it("reads every key's credit hourly as the installation's run, then says any warning owed (D439)", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'credit_watch', trigger: 'scheduler' }),
    });
    expect(response.status).toBe(200);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({
        userId: null,
        kind: 'credit_watch',
        // An hourly bucket: one reading an hour is one point of the pace.
        runKey: expect.stringMatching(/^credit_watch:installation:\d{4}-\d{2}-\d{2}:\d{2}$/),
      }),
    );
    expect(queries.finishRun).toHaveBeenCalledWith(
      expect.any(String),
      'ok',
      expect.objectContaining({ read: 2, opened: 1, notices: { sent: 0, held: 0, failed: 0 } }),
    );
    expect(queries.listCreditWarningNoticesDue).toHaveBeenCalledTimes(1);
    expect(queries.getUser).not.toHaveBeenCalled();
  });

  it('refuses a credit reading that names a user: it is the installation\'s work', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'credit_watch', userId: USER.id }),
    });
    expect(response.status).toBe(400);
  });

  it('answers a minute with no approval for the open due without writing a run (D401)', async () => {
    vi.mocked(queries.hasDueOpenApprovals).mockResolvedValueOnce(false);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'open_approvals', trigger: 'scheduler' }),
    });
    expect(await response.json()).toMatchObject({ status: 'skipped' });
    expect(queries.claimRun).not.toHaveBeenCalled();
  });

  it("claims the installation's one-minute run when an approval for the open is due (D401)", async () => {
    vi.mocked(queries.hasDueOpenApprovals).mockResolvedValueOnce(true);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'open_approvals', trigger: 'scheduler' }),
    });
    expect(await response.json()).toMatchObject({ status: 'ok', result: { filled: 0, retrying: 0 } });
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({ kind: 'open_approvals', userId: null, runKey: expect.stringMatching(/^open_approvals:installation:/) }),
    );
    expect(queries.listDueOpenApprovals).toHaveBeenCalled();
  });

  it('refuses a named user who is not active', async () => {
    vi.mocked(queries.getUser).mockResolvedValueOnce({ ...USER, status: 'disabled' } as never);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot', userId: USER.id }),
    });
    expect(response.status).toBe(409);
    expect(await response.json()).toMatchObject({ error: 'user_not_active' });
  });

  it('fans a user\'s kind out to every active user in turn, and one failure does not stop the next (D161)', async () => {
    const OTHER = { ...USER, id: '00000000-0000-0000-0000-0000000000b2' };
    vi.mocked(queries.listActiveUserIds).mockResolvedValueOnce([USER.id, OTHER.id]);
    vi.mocked(queries.getUser).mockImplementation((async (id: string) => (id === OTHER.id ? OTHER : USER)) as never);
    vi.mocked(queries.listHoldings).mockRejectedValueOnce(new Error('database is down'));
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot', for: 'every_active_user', trigger: 'scheduler' }),
    });
    vi.mocked(queries.getUser).mockImplementation((async () => USER) as never);
    expect(response.status).toBe(500);
    const body = (await response.json()) as { users: number; failed: number; results: { userId: string; status: string }[] };
    expect(body.users).toBe(2);
    expect(body.failed).toBe(1);
    expect(body.results.map((result) => result.userId)).toEqual([USER.id, OTHER.id]);
    expect(body.results[0]?.status).toBe('failed');
    expect(body.results[1]?.status).not.toBe('failed');
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({ userId: OTHER.id, runKey: expect.stringContaining(`snapshot:${OTHER.id}:`) }),
    );
  });

  it("starts a rescreen as the installation's run - no user - and answers 202", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'universe_rescreen', trigger: 'cron' }),
    });
    expect(response.status).toBe(202);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({ userId: null, kind: 'universe_rescreen', trigger: 'cron' }),
    );
    // The AI service finishes it, in the background - not this request.
    expect(queries.finishRun).not.toHaveBeenCalled();
    expect(queries.getUser).not.toHaveBeenCalled();
  });

  it("runs the daily upcoming-IPO tracker as the installation's run and records its answer", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'upcoming_ipos', trigger: 'scheduler' }),
    });
    expect(response.status).toBe(200);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({
        userId: null,
        kind: 'upcoming_ipos',
        runKey: expect.stringMatching(/^upcoming_ipos:installation:\d{4}-\d{2}-\d{2}$/),
        // A search EDGAR answered with a 500 is claimed again by the next hourly ask.
        retryFailed: true,
      }),
    );
    // Histories the cap left for tomorrow are not a degraded run.
    expect(queries.finishRun).toHaveBeenCalledWith(
      expect.any(String),
      'ok',
      expect.objectContaining({ tracked: ['Anthropic, PBC'], deferred: 2 }),
    );
    expect(queries.getUser).not.toHaveBeenCalled();
  });

  it("runs the daily new-listings screen as the installation's run and records its answer", async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'new_listings', trigger: 'scheduler' }),
    });
    expect(response.status).toBe(200);
    expect(queries.claimRun).toHaveBeenCalledWith(
      expect.objectContaining({
        userId: null,
        kind: 'new_listings',
        runKey: expect.stringMatching(/^new_listings:installation:\d{4}-\d{2}-\d{2}$/),
        // A screen Yahoo refused is claimed again by the next hourly ask.
        retryFailed: true,
      }),
    );
    // A listing not described yet waits for tomorrow: not a degraded run.
    expect(queries.finishRun).toHaveBeenCalledWith(
      expect.any(String),
      'ok',
      expect.objectContaining({ admitted: ['ANT'], noDescription: ['LATER'] }),
    );
    expect(queries.getUser).not.toHaveBeenCalled();
  });

  it('deduplicates a repeated run so a double trigger is a no-op', async () => {
    const init = {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'snapshot', userId: USER.id }),
    };
    const first = (await (await app.request('/internal/runs', init)).json()) as { status: string };
    const second = (await (await app.request('/internal/runs', init)).json()) as { status: string };
    expect(first.status).toBe('ok');
    expect(second.status).toBe('skipped');
  });

  it('asks for news about the held instruments and leaves market-feed retention to the AI service', async () => {
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'news_collect' }),
    });
    expect(response.status).toBe(200);
    expect(fakeAi.lastCollectRequest).toMatchObject({
      instruments: [{ instrument_id: 'instrument-1', symbol: 'AAPL' }],
    });
    expect(fakeAi.lastCollectRequest).not.toHaveProperty('market_retention_days');
  });

  it('names instruments that are missing one and reports the ones still unnamed', async () => {
    vi.mocked(queries.listInstrumentsWithoutName).mockResolvedValueOnce([
      { id: 'instrument-1', symbol: 'AAPL' },
      { id: 'instrument-2', symbol: 'ZZZZ' },
    ]);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'instrument_metadata' }),
    });
    expect(response.status).toBe(200);
    const body = (await response.json()) as {
      status: string;
      result: { examined: number; named: number; stillUnnamed: string[] };
    };
    // The fake provider knows AAPL and not ZZZZ, so one row is named and the
    // other keeps its null name - which is a clean run, not a degraded one.
    expect(body.status).toBe('ok');
    expect(body.result).toMatchObject({ examined: 2, named: 1, stillUnnamed: ['ZZZZ'] });
    expect(queries.setInstrumentName).toHaveBeenCalledWith('instrument-1', expect.any(String));
  });

  it('runs a portfolio scan and stores what it finds', async () => {
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 2, suppressed: 1, inserted: [] });
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    expect(response.status).toBe(200);
    const body = (await response.json()) as { status: string; result: { created: number } };
    expect(body.result.created).toBe(2);
    expect(queries.insertObservations).toHaveBeenCalled();
    // Every model call the scan makes is recorded against this user (decision 87).
    expect(fakeAi.lastScanRequest).toMatchObject({ user_id: USER.id });
  });

  it('tells the scan which findings the feed already holds, read with the window and the cap as they stand (D434)', async () => {
    vi.mocked(queries.listRecentDedupeKeys).mockResolvedValueOnce(['price_move:known']);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    expect(response.status).toBe(200);
    expect((fakeAi.lastScanRequest as { known_dedupe_keys?: unknown } | null)?.known_dedupe_keys).toEqual([
      'price_move:known',
    ]);
    // No third argument: a caller that passed its own days or limit would leave the constants unused.
    expect(queries.listRecentDedupeKeys).toHaveBeenLastCalledWith(USER.id, await queries.primaryAgentId(USER.id));
  });

  it('records live quotes for the market benchmarks and hands them to the scan (decision 149)', async () => {
    vi.mocked(queries.findInstrumentsBySymbols).mockResolvedValueOnce([
      { id: 'i-BTC', symbol: 'BTC-USD', name: 'Bitcoin', asset_class: 'crypto', exchange: null, currency: 'USD' },
      { id: 'i-QQQ', symbol: 'QQQ', name: 'Invesco QQQ', asset_class: 'etf', exchange: 'NGM', currency: 'USD' },
    ] as never);
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    expect(response.status).toBe(200);
    expect(queries.findInstrumentsBySymbols).toHaveBeenCalledWith(['SPY', 'QQQ', 'IWM', 'BTC-USD']);
    // Only what a provider priced is recorded: an unpriced benchmark is not invented.
    expect(queries.recordQuotes).toHaveBeenCalledWith([
      expect.objectContaining({ instrumentId: 'i-BTC', priceMinor: 5841233, currency: 'USD' }),
    ]);
    expect((fakeAi.lastScanRequest as { benchmarks?: unknown } | null)?.benchmarks).toEqual([
      { instrument_id: 'i-BTC', symbol: 'BTC-USD' },
      { instrument_id: 'i-QQQ', symbol: 'QQQ' },
    ]);
  });

  it('still scans, with the benchmarks, when their live quotes cannot be recorded', async () => {
    vi.mocked(queries.findInstrumentsBySymbols).mockResolvedValueOnce([
      { id: 'i-BTC', symbol: 'BTC-USD', name: 'Bitcoin', asset_class: 'crypto', exchange: null, currency: 'USD' },
    ] as never);
    vi.mocked(queries.recordQuotes).mockRejectedValueOnce(new Error('database unavailable'));
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    expect(response.status).toBe(200);
    expect((fakeAi.lastScanRequest as { benchmarks?: unknown } | null)?.benchmarks).toEqual([
      { instrument_id: 'i-BTC', symbol: 'BTC-USD' },
    ]);
  });

  it('stores who wrote each explanation, and why the model did not', async () => {
    // The AI service has always reported both and the insert used to drop them,
    // which left the feed unable to say whether a sentence was a model's or a
    // template's. Asserted against what the fake actually emits rather than a
    // hand-written shape, because the last time a consumer was tested against
    // invented producer output the mismatch reached production.
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 1, suppressed: 0, inserted: [] });
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    expect(response.status).toBe(200);
    expect(queries.insertObservations).toHaveBeenCalledWith(
      expect.arrayContaining([
        expect.objectContaining({ narrationSource: 'template', fallbackReason: 'no_provider' }),
      ]),
    );
  });

  it('marks a scan degraded when a rule could not look at what it was given', async () => {
    // "Nothing was found" and "we could not look" must not report the same way.
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 0, suppressed: 0, inserted: [] });
    // Targets are set, as they must be for the AI service to give this reason:
    // with none it never reaches the pricing check.
    vi.mocked(queries.listTargetWeights).mockResolvedValueOnce([
      { instrument_id: 'instrument-aapl', symbol: 'AAPL', name: 'Apple Inc.', weight: '1.0000' },
    ]);
    scanStats = { drift_skipped_reason: '1 of 1 holdings could not be priced (AAPL)' };
    app = buildApp();
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    const body = (await response.json()) as { status: string; result: { skipped: string[] } };
    expect(body.status).toBe('degraded');
    expect(body.result.skipped[0]).toContain('allocation drift');
  });

  it('does not call a scan degraded because nobody set target weights, and still says drift was not checked (D435)', async () => {
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 0, suppressed: 0, inserted: [] });
    const reason = 'no target weights configured';
    scanStats = { drift_skipped_reason: reason };
    app = buildApp();
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    const body = (await response.json()) as { status: string; result: { skipped: string[]; degraded: boolean } };
    expect(body.status).toBe('ok');
    expect(body.result.degraded).toBe(false);
    expect(body.result.skipped).toEqual([`allocation drift: ${reason}`]);
  });

  it('is still degraded with no targets set when a holding has no price', async () => {
    // The AI service says only that there are no targets (it checks that first),
    // so the valuation is all that reports the unpriced holding.
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 0, suppressed: 0, inserted: [] });
    resetConfigForTests();
    app = createApp(
      loadConfig(ENV),
      createFakeAi({
        scanStats: { drift_skipped_reason: 'no target weights configured' },
        unpriceable: [holdingRow.symbol],
      }),
    );
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    const body = (await response.json()) as { status: string; result: { priced: number; holdings: number } };
    expect(body.result.priced).toBeLessThan(body.result.holdings);
    expect(body.status).toBe('degraded');
  });

  it('is still degraded with no targets set when a rule lacked the history it needs', async () => {
    vi.mocked(queries.insertObservations).mockResolvedValueOnce({ created: 0, suppressed: 0, inserted: [] });
    scanStats = { drift_skipped_reason: 'no target weights configured', insufficient_history: ['AAPL'] };
    app = buildApp();
    const response = await app.request('/internal/runs', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': 'internal-test-key' },
      body: JSON.stringify({ kind: 'portfolio_scan', userId: USER.id }),
    });
    const body = (await response.json()) as { status: string; result: { skipped: string[] } };
    expect(body.status).toBe('degraded');
    expect(body.result.skipped).toHaveLength(2);
  });

  it('requires a session to read the observations feed', async () => {
    expect((await app.request('/observations')).status).toBe(401);
  });

  it('serves the observations feed with its evidence intact', async () => {
    vi.mocked(queries.listObservations).mockResolvedValueOnce([
      {
        id: 'obs-1',
        kind: 'price_move',
        severity: 'high',
        subject_kind: 'instrument',
        subject_ref: 'instrument:NVDA',
        headline: 'NVDA moved -8.5%',
        explanation: 'From $129.45 to $118.45.',
        evidence: { change_pct: -0.085 },
        concept_refs: ['daily-return'],
        created_at: new Date('2026-09-16T14:00:00Z'),
      },
    ] as never);
    const cookie = sessionCookie();
    const response = await app.request('/observations', { headers: { cookie } });
    const body = (await response.json()) as { observations: { evidence: unknown }[] };
    // Evidence is returned whole: a claim the reader cannot check is the thing
    // this product exists not to make.
    expect(body.observations[0]!.evidence).toEqual({ change_pct: -0.085 });
  });

  it('returns the standard error shape for an unknown route', async () => {
    const response = await app.request('/nope');
    expect(response.status).toBe(404);
    expect(await response.json()).toMatchObject({ error: 'not_found' });
  });
});
