/**
 * Runtime schemas for every AI-service response the client returns.
 *
 * Why these exist: the AI service is a separate process written in another
 * language. TypeScript has never seen its code, so `JSON.parse(...) as T` in the
 * client was a promise rather than a check. When a field went missing - a
 * deployed service one version behind, a provider returning null where the
 * pydantic model allows it - `price_minor` became `undefined`, `scaleMinor`
 * returned NaN and the dashboard rendered a plausible wrong number with no error
 * anywhere. Guideline 7 says a failure must be visible, so the boundary now
 * parses instead of casting.
 *
 * Why the assertions at the bottom: pydantic is the single source of truth for
 * these shapes, reaching TypeScript through `services/ai/openapi.json` and the
 * generated `../generated/ai-api.d.ts`. A hand-written zod schema is a second,
 * independent description of the same contract, and two descriptions drift -
 * which is the exact problem the codegen exists to prevent. So every schema is
 * pinned to its generated counterpart by `Expect<Equal<...>>`: the assertion
 * holds only if the schema's inferred type is structurally identical to the
 * generated one, field for field, including optionality and nullability.
 *
 * The practical consequence: change a pydantic model, regenerate, and this file
 * stops compiling until the schema is updated. `pnpm -r typecheck` in CI is
 * therefore the drift alarm. Nothing here may be loosened to `z.any()`,
 * `.passthrough()` on a required field or a cast - each would silence the alarm
 * while leaving the schema wrong.
 *
 * Validation is deliberately no stricter than the contract. Anything the wire
 * format genuinely guarantees is enforced (minor units are integers, not floats
 * or NaN; decimal strings actually parse as decimals, because `Number('n/a')` is
 * the NaN that starts the silent-wrong-number chain). Timestamps stay plain
 * strings: Python's ISO output varies between `Z` and `+00:00` offsets, and
 * rejecting a valid response would degrade a whole portfolio to unpriced for no
 * gain in correctness.
 */

import { z } from 'zod';

import type { components } from '../generated/ai-api.js';

/**
 * A decimal number carried as a string, per guideline 4. Matches what
 * `parseToMinor` and `convertMinor` in money.ts are able to read; an
 * unparseable rate silently converts to zero or NaN downstream.
 */
const decimalString = z.string().regex(/^-?\d+(\.\d+)?$/, 'expected a decimal number as a string');

/** Integer minor units. A float or NaN here is a contract violation, not a price. */
const minorUnits = z.number().int();

export const instrumentSchema = z.object({
  asset_class: z.enum(['equity', 'etf', 'crypto', 'fx', 'index', 'unknown']),
  currency: z.string(),
  exchange: z.string().nullable().optional(),
  name: z.string().nullable().optional(),
  source: z.string(),
  symbol: z.string(),
});

export const quoteSchema = z.object({
  as_of: z.string(),
  currency: z.string(),
  day_change_pct: z.number().nullable().optional(),
  delay_seconds: z.number(),
  previous_close_minor: minorUnits.nullable().optional(),
  price_minor: minorUnits,
  source: z.string(),
  stale: z.boolean(),
  symbol: z.string(),
});

export const quoteResponseSchema = z.object({
  missing: z.array(z.string()).optional(),
  quotes: z.array(quoteSchema),
});

export const instrumentUniverseSchema = z.object({
  member: z.boolean(),
  outside_screen: z.enum(['asset_class', 'exchange']).nullable().optional(),
});

export const instrumentResolutionSchema = z.object({
  candidates: z.array(instrumentSchema).optional(),
  confidence: z.number(),
  query: z.string(),
  reason: z.string().nullable().optional(),
  resolved: instrumentSchema.nullable().optional(),
  universe: instrumentUniverseSchema.nullable().optional(),
});

export const symbolMatchSchema = z.object({
  asset_class: z.enum(['equity', 'etf', 'crypto', 'fx', 'index', 'unknown']),
  exchange: z.string().nullable().optional(),
  name: z.string().nullable().optional(),
  source: z.string(),
  symbol: z.string(),
});

export const symbolSearchResponseSchema = z.object({
  matches: z.array(symbolMatchSchema).optional(),
  query: z.string(),
});

export const fxRateSchema = z.object({
  as_of: z.string(),
  base: z.string(),
  quote: z.string(),
  rate: decimalString,
  source: z.string(),
});

export const healthResponseSchema = z.object({
  checks: z.record(z.string(), z.string()).optional(),
  service: z.string(),
  status: z.enum(['ok', 'degraded']),
  version: z.string(),
});

export const observationSchema = z.object({
  kind: z.string(),
  severity: z.enum(['info', 'notable', 'high']),
  subject_ref: z.string(),
  as_of: z.string(),
  headline: z.string(),
  explanation: z.string(),
  // Evidence is deliberately unconstrained: it is the rule's own record of what
  // it measured, and every rule carries different figures. Narrowing it here
  // would mean editing this file whenever a rule learns to record one more
  // number, which is exactly the coupling the validator does not need.
  evidence: z.record(z.string(), z.unknown()).optional(),
  concept_refs: z.array(z.string()).optional(),
  dedupe_key: z.string(),
  narration_source: z.enum(['llm', 'template']),
  // Required, not optional: it carries a plain default of "none", which pydantic
  // publishes as a default and the generator therefore treats as always present.
  fallback_reason: z.string(),
  // Optional on the wire because pydantic publishes a default; the orchestrator
  // stores `{}` for a response without it, which reads as "English only".
  localized: z.record(z.string(), z.object({ headline: z.string(), explanation: z.string() })).optional(),
});

// Counters carry plain defaults, which pydantic publishes as a `default` and the
// generator therefore treats as always present. The two collections use
// default_factory, which publishes no default and so arrives optional. Matching
// that split exactly is the whole point of the assertions below.
export const scanStatsSchema = z.object({
  subjects: z.number().int(),
  subjects_with_history: z.number().int(),
  findings: z.number().int(),
  already_known: z.number().int(),
  held_in_episode: z.number().int(),
  narrated_by_llm: z.number().int(),
  narration_fallbacks: z.record(z.string(), z.number().int()).optional(),
  drift_skipped_reason: z.string().nullish(),
  insufficient_history: z.array(z.string()).optional(),
  // Every finding, new or already known - what ends a proposal episode (decision 92).
  seen: z
    .array(
      z.object({
        kind: z.string(),
        subject_ref: z.string(),
        severity: z.enum(['info', 'notable', 'high']),
      }),
    )
    .optional(),
});

export const portfolioScanResponseSchema = z.object({
  observations: z.array(observationSchema),
  stats: scanStatsSchema,
});

// Counters always present; lists and the map optional (default_factory).
export const newsCollectResponseSchema = z.object({
  fetched: z.number().int(),
  stored: z.number().int(),
  inserted: z.number().int(),
  duplicate_urls: z.number().int(),
  duplicate_content: z.number().int(),
  empty_bodies: z.number().int(),
  entity_links: z.number().int(),
  instruments: z.number().int(),
  since: z.string(),
  providers_used: z.array(z.string()).optional(),
  provider_failures: z.array(z.string()).optional(),
  linked_symbols: z.record(z.string(), z.number().int()).optional(),
  market_articles: z.number().int(),
  pruned: z.number().int(),
  suspected_networks: z
    .array(
      z.object({
        source: z.string(),
        headlines: z.number().int(),
        templated: z.number().int(),
      }),
    )
    .optional(),
});

export const dailyClosePointSchema = z.object({
  day: z.string(),
  price_minor: z.number().int(),
  currency: z.string(),
  as_of: z.string(),
});

export const priceHistoryResponseSchema = z.object({
  instrument_id: z.string(),
  days: z.number().int(),
  closes: z.array(dailyClosePointSchema),
});

export const marketCalendarStatusSchema = z.object({
  exchange: z.string(),
  calendar: z.string(),
  as_of: z.string(),
  is_open: z.boolean(),
  session_closes_at: z.string().nullable(),
  early_close: z.boolean(),
  next_open: z.string(),
  covered_until: z.string(),
});

export const marketSessionSchema = z.object({
  day: z.string(),
  opens_at: z.string(),
  closes_at: z.string(),
  early_close: z.boolean(),
});

export const marketSessionsSchema = z.object({
  exchange: z.string(),
  calendar: z.string(),
  sessions: z.array(marketSessionSchema),
});

export const researchRunStartedSchema = z.object({
  run_id: z.string(),
  agent_id: z.string(),
  holdings: z.number().int(),
});

export const agentScanResponseSchema = z.object({
  scan_id: z.string(),
  outcome: z.enum([
    'trade',
    'no_trade',
    'invalid_answer',
    'budget_reached',
    'step_limit',
    'failed',
    'rule_rejected',
    'cap_reached',
    'own_key_failed',
    'own_key_required',
    'no_credit',
    'provider_refused',
  ]),
  steps: z.number().int(),
  cost_micro_usd: z.number().int(),
  model: z.string().nullable(),
  // D197: up to the agent's limit of trades, kept first, then any refused with why.
  answer: z
    .object({
      trades: z
        .array(
          z.object({
            decision: z.enum(['buy', 'sell']).nullable().optional(),
            symbol: z.string().nullable().optional(),
            quantity: z.string().nullable().optional(),
            thesis: z.string().nullable().optional(),
            price_minor: z.number().int().nullable().optional(),
            price_as_of: z.string().nullable().optional(),
            funded_by: z.array(z.string()).optional(),
            refused: z.boolean(),
            problems: z.array(z.string()).optional(),
            // D214: a refused trade's first fault, by name; absent on older answers.
            code: z
              .enum([
                'malformed',
                'decision_limit',
                'duplicate',
                'already_waiting',
                'not_tradable',
                'holding',
                'thesis',
                'figures',
                'no_price',
                'too_small',
                'cash',
                'mandate',
                'not_this_trade',
              ])
              .nullable()
              .optional(),
          }),
        )
        .optional(),
      thesis: z.string().nullable().optional(),
      problems: z.array(z.string()).optional(),
      // D237: a pass that never quoted its cash above the buffer.
      cash_unjustified: z.boolean(),
    })
    .nullable(),
  error: z.string().nullable(),
});

export const mandateCheckResponseSchema = z.object({
  status: z.enum(['checked', 'skipped']),
  reason: z
    .enum([
      'no_instructions',
      'no_settings',
      'budget_spent',
      'no_model',
      'failed',
      'own_key_required',
      'own_key_failed',
      'safety_limit_reached',
      'no_credit',
    ])
    .nullable()
    .optional(),
  conflicts: z
    .array(
      z.object({
        setting: z.enum([
          'risk',
          'horizon',
          'style',
          'max_position',
          'cash_buffer',
          'max_holdings',
          'etfs',
          'market_caps',
          'sectors',
          'blocked',
        ]),
        quote: z.string(),
      }),
    )
    .optional(),
});

export const assistantReplySchema = z.object({
  conversation_id: z.string().nullable(),
  message_id: z.string().nullable(),
  outcome: z.enum([
    'answer',
    'decline',
    'clarify',
    'failed',
    'budget_reached',
    'cap_reached',
    'no_model',
    'own_key_failed',
    'own_key_required',
    'no_credit',
  ]),
  reason: z.enum(['off_domain', 'advice', 'action', 'prompt']).nullable(),
  text: z.string(),
  sources: z.array(
    z.object({
      kind: z.enum(['news', 'concept', 'page', 'data']),
      label: z.string(),
      url: z.string().nullable().optional(),
      link: z.string().nullable().optional(),
      published: z.string().nullable().optional(),
    }),
  ),
  suggestions: z.array(z.string()),
  proposal_draft: z
    .object({ action: z.enum(['buy_more', 'trim', 'sell', 'buy']), symbol: z.string(), reason: z.string() })
    .nullable()
    .optional(),
  model: z.string().nullable(),
  fallback_from: z.string().nullable().optional(),
  cost_micro_usd: z.number().int(),
  steps: z.number().int(),
});

export const installationKeysResponseSchema = z.object({
  keys: z.array(
    z.object({
      name: z.string(),
      provider: z.string(),
      is_set: z.boolean(),
      serves: z.array(z.enum(['llm', 'embeddings', 'market_data', 'news'])),
      unused: z.enum(['no_adapter', 'not_chosen']).nullable(),
      testable: z.boolean(),
      last_error: z.object({ at: z.string(), message: z.string() }).nullable(),
    }),
  ),
});

export const installationKeyTestResponseSchema = z.object({
  ok: z.boolean(),
  detail: z.string().nullable(),
  checked_at: z.string(),
});

export const llmListedModelsResponseSchema = z.object({
  choosable: z.boolean(),
  live: z.boolean(),
  default_models: z.object({ explain: z.string(), agent: z.string(), assistant: z.string() }),
  models: z.array(
    z.object({
      id: z.string(),
      name: z.string(),
      prompt_usd_per_mtok: z.string(),
      completion_usd_per_mtok: z.string(),
      tested_for: z.array(z.enum(['explain', 'agent', 'assistant'])),
      scan_estimate_micro_usd: z.number().int(),
    }),
  ),
});

const llmModelResolutionShape = {
  saved: z.string().nullable(),
  effective: z.string().nullable(),
  fallback: z.boolean(),
};

export const userLlmModelsResponseSchema = z.object({
  choosable: z.boolean(),
  live: z.boolean(),
  choices: z.array(z.object({ scope: z.enum(['explain', 'assistant']), ...llmModelResolutionShape })),
  agents: z.array(z.object({ agent_id: z.string(), name: z.string(), ...llmModelResolutionShape })),
});

/** The installation's key's last hourly credit reading (D439, D442); money in micro-USD. */
export const llmCreditWatchSchema = z.object({
  read_at: z.string(),
  outcome: z.enum(['ok', 'unreadable']),
  key_limit_micro_usd: z.number().int().nullable(),
  key_remaining_micro_usd: z.number().int().nullable(),
  account_remaining_micro_usd: z.number().int().nullable(),
  remaining_micro_usd: z.number().int().nullable(),
  binding: z.enum(['account', 'key']).nullable(),
  pace_micro_usd_per_day: z.number().int().nullable(),
  pace_basis: z.enum(['readings', 'calls']).nullable(),
  days_left: z.string().nullable(),
});

export const llmCreditsResponseSchema = z.object({
  provider: z.string(),
  credits: z
    .object({ purchased_usd: z.string(), used_usd: z.string(), remaining_usd: z.string() })
    .nullable(),
  watch: llmCreditWatchSchema.nullable().optional(),
});

/** One hourly `credit_watch` run (D439-D441). */
export const creditWatchResponseSchema = z.object({
  status: z.enum(['done', 'unavailable']),
  reason: z.string().nullable().optional(),
  keys: z.number().int(),
  read: z.number().int(),
  unreadable: z.number().int(),
  opened: z.number().int(),
  closed: z.number().int(),
  deleted: z.number().int(),
});

export const backfillResponseSchema = z.object({
  written: z.number().int(),
  already_present: z.number().int(),
  per_symbol: z.record(z.string(), z.number().int()).optional(),
  without_history: z.array(z.string()).optional(),
  not_final: z.number().int(),
});

// --- Compile-time drift detection -------------------------------------------
//
// `Equal` is the standard function-identity trick: two types are identical only
// if the compiler cannot distinguish the conditional types built from them, so
// it rejects the near-misses a plain `extends` check waves through - a widened
// `string`, an added field, an optional that became required.

type Equal<A, B> =
  (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;

type Expect<T extends true> = T;

type Schemas = components['schemas'];

// Each line fails to compile if the schema above and the generated type from
// pydantic have parted ways. Do not delete one to make a build pass.
export type _AssertInstrument = Expect<
  Equal<z.infer<typeof instrumentSchema>, Schemas['Instrument']>
>;
export type _AssertQuote = Expect<Equal<z.infer<typeof quoteSchema>, Schemas['Quote']>>;
export type _AssertQuoteResponse = Expect<
  Equal<z.infer<typeof quoteResponseSchema>, Schemas['QuoteResponse']>
>;
export type _AssertInstrumentUniverse = Expect<
  Equal<z.infer<typeof instrumentUniverseSchema>, Schemas['InstrumentUniverse']>
>;
export type _AssertInstrumentResolution = Expect<
  Equal<z.infer<typeof instrumentResolutionSchema>, Schemas['InstrumentResolution']>
>;
export type _AssertSymbolMatch = Expect<
  Equal<z.infer<typeof symbolMatchSchema>, Schemas['SymbolMatch']>
>;
export type _AssertSymbolSearchResponse = Expect<
  Equal<z.infer<typeof symbolSearchResponseSchema>, Schemas['SymbolSearchResponse']>
>;
export type _AssertFxRate = Expect<Equal<z.infer<typeof fxRateSchema>, Schemas['FxRate']>>;
export type _AssertObservation = Expect<
  Equal<z.infer<typeof observationSchema>, Schemas['ObservationOut']>
>;
export type _AssertScanStats = Expect<Equal<z.infer<typeof scanStatsSchema>, Schemas['ScanStatsOut']>>;
export type _AssertPriceHistory = Expect<
  Equal<z.infer<typeof priceHistoryResponseSchema>, Schemas['PriceHistoryResponse']>
>;
export type _AssertMarketCalendar = Expect<
  Equal<z.infer<typeof marketCalendarStatusSchema>, Schemas['MarketCalendarStatus']>
>;
export type _AssertMarketSessions = Expect<
  Equal<z.infer<typeof marketSessionsSchema>, Schemas['MarketSessions']>
>;
export type _AssertAgentScan = Expect<
  Equal<z.infer<typeof agentScanResponseSchema>, Schemas['AgentScanResponse']>
>;
export type _AssertResearchRunStarted = Expect<
  Equal<z.infer<typeof researchRunStartedSchema>, Schemas['ResearchRunStarted']>
>;
export type _AssertMandateCheckResponse = Expect<
  Equal<z.infer<typeof mandateCheckResponseSchema>, Schemas['MandateCheckResponse']>
>;
export type _AssertAssistantReply = Expect<
  Equal<z.infer<typeof assistantReplySchema>, Schemas['AssistantReply']>
>;
export type _AssertInstallationKeys = Expect<
  Equal<z.infer<typeof installationKeysResponseSchema>, Schemas['InstallationKeysResponse']>
>;
export type _AssertInstallationKeyTest = Expect<
  Equal<z.infer<typeof installationKeyTestResponseSchema>, Schemas['InstallationKeyTestResponse']>
>;
export type _AssertLlmListedModels = Expect<
  Equal<z.infer<typeof llmListedModelsResponseSchema>, Schemas['LlmListedModelsResponse']>
>;
export type _AssertUserLlmModels = Expect<
  Equal<z.infer<typeof userLlmModelsResponseSchema>, Schemas['UserLlmModelsResponse']>
>;
export type _AssertLlmCredits = Expect<
  Equal<z.infer<typeof llmCreditsResponseSchema>, Schemas['LlmCreditsResponse']>
>;
export type _AssertCreditWatch = Expect<
  Equal<z.infer<typeof creditWatchResponseSchema>, Schemas['CreditWatchResponse']>
>;
export type _AssertBackfill = Expect<
  Equal<z.infer<typeof backfillResponseSchema>, Schemas['BackfillResponse']>
>;
export type _AssertPortfolioScan = Expect<
  Equal<z.infer<typeof portfolioScanResponseSchema>, Schemas['PortfolioScanResponse']>
>;
export type _AssertNewsCollect = Expect<
  Equal<z.infer<typeof newsCollectResponseSchema>, Schemas['NewsCollectResponse']>
>;
export const narrationConfigSchema = z.object({
  provider: z.string(),
  enabled: z.boolean(),
  daily_budget_usd: z.string(),
});

export type _AssertNarrationConfig = Expect<
  Equal<z.infer<typeof narrationConfigSchema>, Schemas['NarrationConfigResponse']>
>;

/** A user's own OpenRouter key, as the AI service may describe it: never the key (D206). */
export const ownLlmKeyStateSchema = z.object({
  available: z.boolean(),
  key: z
    .object({
      last_four: z.string(),
      status: z.enum(['valid', 'failed']),
      saved_at: z.string(),
      failed_at: z.string().nullable(),
      failure: z.enum(['rejected']).nullable(),
    })
    .nullable(),
});

export type _AssertOwnLlmKeyState = Expect<
  Equal<z.infer<typeof ownLlmKeyStateSchema>, Schemas['OwnLlmKeyState']>
>;

export const ownLlmKeyUsageStateSchema = ownLlmKeyStateSchema.extend({
  usage: z
    .object({
      limit_micro_usd: z.number().int().nullable(),
      limit_remaining_micro_usd: z.number().int().nullable(),
      limit_reset: z.string().nullable(),
      usage_daily_micro_usd: z.number().int(),
      usage_weekly_micro_usd: z.number().int(),
      usage_monthly_micro_usd: z.number().int(),
      read_at: z.string(),
    })
    .nullable(),
});

export type _AssertOwnLlmKeyUsageState = Expect<
  Equal<z.infer<typeof ownLlmKeyUsageStateSchema>, Schemas['OwnLlmKeyUsageState']>
>;

export const conceptSectionSchema = z.object({
  id: z.string(),
  ord: z.number(),
  heading: z.string().nullable(),
  text: z.string(),
});

export const conceptDocumentSchema = z.object({
  slug: z.string(),
  title: z.string(),
  source: z.string(),
  uri: z.string().nullable(),
  license: z.string(),
  sections: z.array(conceptSectionSchema),
});

export const conceptSearchMatchSchema = z.object({
  chunk_id: z.string(),
  document_id: z.string(),
  concept_slug: z.string().nullable(),
  title: z.string(),
  heading: z.string().nullable(),
  ord: z.number(),
  text: z.string(),
  score: z.number(),
  // Null means that half of the hybrid did not return this chunk at all, which
  // is a different statement from ranking it last. A null `vector_rank` on
  // every match is how a reader can tell the corpus has never been embedded -
  // a state that otherwise looks exactly like working hybrid retrieval.
  vector_rank: z.number().nullable(),
  text_rank: z.number().nullable(),
});

export const conceptSearchResponseSchema = z.object({
  query: z.string(),
  matches: z.array(conceptSearchMatchSchema),
  embedding_model: z.string(),
  // False while the configured embedder ranks by word overlap alone. On the
  // wire rather than in a log, because a ranking produced by shared words is
  // indistinguishable from one produced by understanding the question, and the
  // difference is the whole of the owed embeddings migration.
  vector_is_semantic: z.boolean(),
});

export type _AssertConceptSearchMatch = Expect<
  Equal<z.infer<typeof conceptSearchMatchSchema>, Schemas['ConceptSearchMatch']>
>;
export type _AssertConceptSearchResponse = Expect<
  Equal<z.infer<typeof conceptSearchResponseSchema>, Schemas['ConceptSearchResponse']>
>;

export type _AssertConceptSection = Expect<
  Equal<z.infer<typeof conceptSectionSchema>, Schemas['ConceptSection']>
>;
export type _AssertConceptDocument = Expect<
  Equal<z.infer<typeof conceptDocumentSchema>, Schemas['ConceptDocumentResponse']>
>;

export type _AssertHealthResponse = Expect<
  Equal<z.infer<typeof healthResponseSchema>, Schemas['HealthResponse']>
>;

export const profileRequestResponseSchema = z.object({
  symbol: z.string(),
  // `queued`: fetched after the answer. `unavailable`: this installation fetches
  // no profiles (a fixture-only chain) - a configuration, not a failure.
  status: z.enum(['queued', 'already_profiled', 'in_progress', 'unavailable']),
});

export type _AssertProfileRequestResponse = Expect<
  Equal<z.infer<typeof profileRequestResponseSchema>, Schemas['ProfileRequestResponse']>
>;

export const rescreenResponseSchema = z.object({
  run_id: z.string(),
  // `started`: the AI service builds in the background and finishes the run
  // itself. `unavailable`: the installation cannot rescreen (`reason` says why).
  status: z.enum(['started', 'in_progress', 'unavailable', 'not_running']),
  reason: z.string().nullable().optional(),
});

export const newListingsResponseSchema = z.object({
  // `done`: the screen ran; the lists say what became of each candidate.
  // `unavailable`: no profile source here (`reason` says why).
  status: z.enum(['done', 'unavailable']),
  reason: z.string().nullable().optional(),
  screened: z.number().int(),
  kept: z.number().int(),
  candidates: z.number().int(),
  same_company: z.number().int(),
  deferred: z.number().int(),
  admitted: z.array(z.string()).optional(),
  no_listing: z.array(z.string()).optional(),
  outside_screen: z.array(z.string()).optional(),
  no_description: z.array(z.string()).optional(),
  no_currency: z.array(z.string()).optional(),
  failed: z.array(z.string()).optional(),
  unembedded: z.array(z.string()).optional(),
});

export type _AssertNewListingsResponse = Expect<
  Equal<z.infer<typeof newListingsResponseSchema>, Schemas['NewListingsResponse']>
>;

export const upcomingIposResponseSchema = z.object({
  // `done`: the searches ran. `unavailable`: FILINGS_PROVIDER is off (`reason`).
  status: z.enum(['done', 'unavailable']),
  reason: z.string().nullable().optional(),
  searched: z.number().int(),
  tracked: z.array(z.string()).optional(),
  excluded: z.record(z.string(), z.number().int()).optional(),
  advanced: z.array(z.string()).optional(),
  listed: z.array(z.string()).optional(),
  failed: z.array(z.string()).optional(),
  deferred: z.number().int(),
});

export type _AssertUpcomingIposResponse = Expect<
  Equal<z.infer<typeof upcomingIposResponseSchema>, Schemas['UpcomingIposResponse']>
>;

export type _AssertRescreenResponse = Expect<
  Equal<z.infer<typeof rescreenResponseSchema>, Schemas['RescreenResponse']>
>;
