/** A stand-in for the AI service, driven by the same fixture prices as the real one. */

import type { AiClient } from '@traders/shared/ai';

const PRICES: Record<string, { price: number; previous: number; currency: string; assetClass: string }> = {
  AAPL: { price: 23214, previous: 22979, currency: 'USD', assetClass: 'equity' },
  VOO: { price: 51208, previous: 51022, currency: 'USD', assetClass: 'etf' },
  'BTC-USD': { price: 5841233, previous: 5712010, currency: 'USD', assetClass: 'crypto' },
  'SAP.DE': { price: 19640, previous: 19405, currency: 'EUR', assetClass: 'equity' },
};

const FX: Record<string, string> = { EURUSD: '1.1043', USDUSD: '1' };

export interface FakeAiOptions {
  /** Observations the scan should return. */
  observations?: unknown[];
  /** Stats overrides, for exercising the skipped-rule paths. */
  scanStats?: Record<string, unknown>;
  /** Symbols to pretend no provider can price. */
  unpriceable?: string[];
  /** Currency pairs to pretend are unavailable, e.g. ['EURUSD']. */
  missingFx?: string[];
  /** Symbols to return as ambiguous, with candidates. */
  ambiguous?: Record<string, string[]>;
  /** Symbols the universe does not hold, with the screen rule that keeps each out (null: none). */
  outsideUniverse?: Record<string, 'asset_class' | 'exchange' | null>;
  /** Symbols whose quote is served from a cache past its TTL. */
  stale?: string[];
}

/** The last scan request the fake received, so a test can assert what was sent. */
export let lastScanRequest: { known_dedupe_keys?: string[]; user_id?: string | null } | null = null;
export let lastCollectRequest: Record<string, unknown> | null = null;

export function createFakeAi(options: FakeAiOptions = {}): AiClient {
  lastScanRequest = null;
  const unpriceable = new Set((options.unpriceable ?? []).map((s) => s.toUpperCase()));
  const stale = new Set((options.stale ?? []).map((s) => s.toUpperCase()));
  const missingFx = new Set(options.missingFx ?? []);

  const client = {
    /** D254: a run that starts at once, unless a test replaces this. */
    async startResearch() {
      return { run_id: 'c0000000-0000-0000-0000-000000000001', agent_id: 'c0000000-0000-0000-0000-0000000000a1', holdings: 2 };
    },
    /** D176: no conflicts, unless a test replaces this. */
    async checkMandate() {
      return { status: 'checked' as const, reason: null, conflicts: [] };
    },
    /** OpenRouter's list as the AI service filters it (D283): the tested model only. */
    async llmListed() {
      return {
        choosable: true,
        live: true,
        default_models: {
          explain: 'google/gemini-3.5-flash-lite',
          agent: 'google/gemini-3.5-flash-lite',
          assistant: 'google/gemini-3.5-flash-lite',
        },
        models: [
          {
            id: 'google/gemini-3.5-flash-lite',
            name: 'Google: Gemini 3.5 Flash-Lite',
            prompt_usd_per_mtok: '0.3',
            completion_usd_per_mtok: '2.5',
            tested_for: ['explain', 'agent', 'assistant'] as ('explain' | 'agent' | 'assistant')[],
            scan_estimate_micro_usd: 900,
          },
        ],
      };
    },
    /** A user who chose nothing, with no agent that scans (D244). */
    async userLlmModels() {
      const nothing = { saved: null, effective: 'google/gemini-3.5-flash-lite', fallback: false };
      return {
        choosable: true,
        live: true,
        choices: [
          { scope: 'explain' as const, ...nothing },
          { scope: 'assistant' as const, ...nothing },
        ],
        agents: [],
      };
    },
    /** The daily upcoming-IPO run: one company tracked, a SPAC excluded, one history left for tomorrow. */
    async upcomingIpos() {
      return {
        status: 'done' as const,
        reason: null,
        searched: 400,
        tracked: ['Anthropic, PBC'],
        excluded: { blank_check: 1 },
        advanced: ['Anthropic, PBC: priced'],
        listed: [],
        failed: [],
        deferred: 2,
      };
    },
    /** The daily new-listings screen: one listing admitted, one Yahoo has not described yet. */
    async newListings() {
      return {
        status: 'done' as const,
        reason: null,
        screened: 5400,
        kept: 5265,
        candidates: 2,
        same_company: 0,
        deferred: 0,
        admitted: ['ANT'],
        no_listing: [],
        outside_screen: [],
        no_description: ['LATER'],
        no_currency: [],
        failed: [],
        unembedded: [],
      };
    },
    /** The hourly credit reading: two keys read, one warning opened. */
    async creditWatch() {
      return {
        status: 'done' as const,
        reason: null,
        keys: 2,
        read: 2,
        unreadable: 0,
        opened: 1,
        closed: 0,
        deleted: 0,
      };
    },
    /** A claimed rescreen, accepted: the real one builds in the background. */
    async rescreen(runId: string) {
      return { run_id: runId, status: 'started' as const, reason: null };
    },
    async quotes(symbols: string[]) {
      const quotes = [];
      const missing: string[] = [];
      for (const raw of symbols) {
        const symbol = raw.toUpperCase();
        const entry = PRICES[symbol];
        if (!entry || unpriceable.has(symbol)) {
          missing.push(symbol);
          continue;
        }
        quotes.push({
          symbol,
          price_minor: entry.price,
          currency: entry.currency,
          as_of: '2026-09-14T12:00:00Z',
          source: 'fake',
          delay_seconds: 0,
          previous_close_minor: entry.previous,
          day_change_pct: Number((((entry.price - entry.previous) / entry.previous) * 100).toFixed(4)),
          stale: stale.has(symbol),
        });
      }
      return { quotes, missing };
    },

    async searchInstruments(query: string) {
      const needle = query.trim().toLowerCase();
      const matches = Object.keys(PRICES)
        .filter((symbol) => symbol.toLowerCase().startsWith(needle))
        .map((symbol) => ({ symbol, name: symbol, asset_class: 'equity' as const, exchange: 'TEST', source: 'fake' }));
      return { query, matches };
    },

    async resolveInstrument(query: string) {
      const symbol = query.toUpperCase();
      const candidates = options.ambiguous?.[symbol];
      if (candidates) {
        return {
          query,
          resolved: null,
          candidates: candidates.map((candidate) => ({
            symbol: candidate,
            name: candidate,
            asset_class: 'equity',
            exchange: 'TEST',
            currency: 'USD',
            source: 'fake',
          })),
          confidence: 0.5,
          reason: 'ambiguous',
        };
      }
      const entry = PRICES[symbol];
      if (!entry || unpriceable.has(symbol)) {
        return { query, resolved: null, candidates: [], confidence: 0, reason: 'unknown symbol' };
      }
      return {
        query,
        resolved: {
          symbol,
          name: symbol,
          asset_class: entry.assetClass,
          exchange: 'TEST',
          currency: entry.currency,
          source: 'fake',
        },
        candidates: [],
        confidence: 1,
        reason: 'exact match',
        universe:
          options.outsideUniverse && symbol in options.outsideUniverse
            ? { member: false, outside_screen: options.outsideUniverse[symbol] }
            : { member: true, outside_screen: null },
      };
    },

    async fxRate(base: string, quote: string) {
      const key = `${base.toUpperCase()}${quote.toUpperCase()}`;
      if (missingFx.has(key)) throw new Error(`no FX rate for ${key}`);
      const rate = base.toUpperCase() === quote.toUpperCase() ? '1' : FX[key];
      if (!rate) throw new Error(`no FX rate for ${key}`);
      return { base, quote, rate, as_of: '2026-09-14T12:00:00Z', source: 'fake' };
    },

    async portfolioScan(payload: { known_dedupe_keys?: string[] }) {
      lastScanRequest = payload;
      return {
        observations: options.observations ?? [
          {
            kind: 'price_move',
            severity: 'high',
            subject_ref: 'instrument:AAPL',
            as_of: '2026-09-16T14:00:00Z',
            headline: 'AAPL moved -8.5%',
            explanation: 'From $129.45 to $118.45.',
            evidence: { change_pct: -0.085 },
            concept_refs: ['daily-return'],
            dedupe_key: 'price_move:test',
            narration_source: 'template',
            fallback_reason: 'no_provider',
          },
        ],
        stats: {
          subjects: 1,
          subjects_with_history: 1,
          findings: 1,
          narrated_by_llm: 0,
          already_known: 0,
          narration_fallbacks: { no_provider: 1 },
          drift_skipped_reason: null,
          insufficient_history: [],
          ...(options.scanStats ?? {}),
        },
      };
    },

    async collectNews(payload: Record<string, unknown>) {
      lastCollectRequest = payload;
      return {
        fetched: 0,
        stored: 0,
        inserted: 0,
        duplicate_urls: 0,
        duplicate_content: 0,
        empty_bodies: 0,
        entity_links: 0,
        instruments: 1,
        since: '2026-09-14T12:00:00Z',
        providers_used: ['fake'],
        provider_failures: [],
        market_articles: 0,
        pruned: 0,
        suspected_networks: [],
      };
    },

    async health() {
      return { status: 'ok' as const, service: 'ai-service', version: 'test', checks: {} };
    },
  };

  return client as unknown as AiClient;
}
