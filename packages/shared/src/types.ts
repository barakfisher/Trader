/**
 * The orchestrator <-> web contract.
 *
 * Wire format rules:
 *  - money: integer minor units in the field name suffixed `Minor`, always paired
 *    with a currency code somewhere in the same object;
 *  - decimal quantities: strings, so no precision is lost in JSON;
 *  - timestamps: ISO 8601 UTC strings.
 */

import type { LocalizedTexts, UiLanguage } from './language.js';
import type { ActionableRating } from './research.js';

export type AssetClass = 'equity' | 'etf' | 'crypto' | 'fx' | 'index' | 'unknown';

export interface Instrument {
  id: string;
  symbol: string;
  name: string | null;
  assetClass: AssetClass;
  exchange: string | null;
  currency: string;
}

export interface QuoteInfo {
  priceMinor: number;
  currency: string;
  asOf: string;
  source: string;
  delaySeconds: number;
  dayChangePct: number | null;
  stale: boolean;
}

/** A holding with valuation applied, in the user's base currency. */
export interface HoldingView {
  id: string;
  instrument: Instrument;
  quantity: string;
  costBasisMinor: number | null;
  costCurrency: string;
  openedAt: string | null;
  notes: string | null;
  quote: QuoteInfo | null;
  /** Null when no provider could price the instrument. */
  valueMinor: number | null;
  costMinor: number | null;
  pnlMinor: number | null;
  pnlPct: number | null;
  weightPct: number | null;
  fxRate: string | null;
}

export interface AllocationSlice {
  key: string;
  label: string;
  valueMinor: number;
  weightPct: number;
}

export interface PortfolioSummary {
  baseCurrency: string;
  totalValueMinor: number;
  /**
   * What was paid for the holdings P&L can be measured on: priced, with a cost
   * basis. A holding without one is not counted at zero cost - that read its
   * whole value as profit (D230) - it is named in `uncostedSymbols` instead.
   */
  totalCostMinor: number;
  /** Value minus cost over the same holdings as `totalCostMinor`; null when there are none. */
  pnlMinor: number | null;
  pnlPct: number | null;
  dayChangeMinor: number | null;
  dayChangePct: number | null;
  holdingsCount: number;
  pricedCount: number;
  /** Symbols no provider could price; surfaced in the UI, never silently dropped. */
  unpricedSymbols: string[];
  /** Symbols held with no cost basis: left out of cost and P&L, and the UI asks for one (D230). */
  uncostedSymbols: string[];
  /** True when any quote was served stale or any symbol is unpriced. */
  degraded: boolean;
  asOf: string;
}

/**
 * An agent: the user's real portfolio (the primary, "Main portfolio") or a
 * simulated one with a paper budget (`docs/PROPOSAL-MULTI-AGENT.md`).
 *
 * `name` is the stored name; a client renders the primary through its own
 * catalogue instead, so the real portfolio is named in the reader's language.
 */
export type AgentState = 'active' | 'paused' | 'archived';

export interface AgentView {
  id: string;
  name: string;
  isPrimary: boolean;
  /** Free text the agent will decide by from Stage 4 (decision D20); stored now, read by nothing yet. */
  persona: string | null;
  /** The notional starting budget (decision D2), integer minor units. Null for the primary. */
  budgetMinor: number | null;
  /** Cash on hand (migration 0040), integer minor units. Null for the primary, which has none (D1). */
  cashMinor: number | null;
  currency: string;
  state: AgentState;
  holdingsCount: number;
  createdAt: string;
  /** When scheduled scans run (D46); null for the primary, which never scans (D1). */
  scanSchedule: ScanSchedule | null;
  /** Trades one scan may decide (D197); null for the primary. */
  maxDecisions: number | null;
  /** The scan running now - one at a time per agent - so *Run a scan now* can say so (D195); null when none. */
  runningScan: { trigger: AgentScanTrigger; startedAt: string } | null;
  /** The daily model allowance in integer micro-USD (D45); null for the primary. */
  llmBudgetMicroUsd: number | null;
  /** Spent on scans since midnight UTC - the day the AI service's check counts. */
  llmSpentTodayMicroUsd: number | null;
  /** What one scan is expected to cost (D46); null for the primary. */
  scanCost: ScanCostEstimate | null;
  /** An active agent with neither instructions nor a mandate never scans and is never billed (D52, D174). */
  waitingForBrief: boolean;
  /** Its scheduled scans on this installation (D71); on `GET /agents/:id` only. */
  scheduling?: AgentScheduling;
  /** The template creator's settings (0057); null for the primary, which has none (D1). */
  mandate: AgentMandate | null;
  /**
   * What the agent follows (0090, D412): each scan's briefing lists what the universe
   * holds on each topic. A direction, not a limit: no buy is refused for being
   * off-topic. Empty is no topics section (D414); null for the primary.
   */
  topics: string[] | null;
  /**
   * Where the instructions contradict the settings (D176-D178): the last check's
   * conflicts, while the instructions and settings it judged are unchanged and the
   * user has not dismissed it. Null otherwise, and when it found none.
   */
  instructionsConflicts: InstructionsConflict[] | null;
}

/** What a conflict may name (D176): the settings the check states to the model. */
export const CONFLICT_SETTINGS = [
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
] as const;
export type ConflictSetting = (typeof CONFLICT_SETTINGS)[number];

/** A setting the instructions contradict, and the user's own words that do - checked to be theirs. */
export interface InstructionsConflict {
  setting: ConflictSetting;
  quote: string;
}

/** `POST /agents/:id/instructions-check`: checked, or skipped and why - never an error (D177). */
export interface InstructionsCheckResult {
  status: 'checked' | 'skipped';
  reason:
    | 'no_instructions'
    | 'no_settings'
    | 'budget_spent'
    | 'no_model'
    | 'failed'
    | PayerRefusal
    /** OpenRouter refused the check's call because no credit was left (D436). */
    | 'no_credit'
    | null;
  conflicts: InstructionsConflict[];
}

/** How long an agent means to hold (D166). There is no day trading. */
export const HORIZONS = ['short', 'medium', 'long'] as const;
export type Horizon = (typeof HORIZONS)[number];

/** The voice of a thesis (D170). */
export const THESIS_STYLES = ['academic', 'growth', 'contrarian'] as const;
export type ThesisStyle = (typeof THESIS_STYLES)[number];

/** Equity size bands by stored market cap (D172): mega >= $200B, large >= $10B, mid >= $2B. */
export const MARKET_CAPS = ['mega', 'large', 'mid', 'small'] as const;
export type MarketCap = (typeof MARKET_CAPS)[number];

/** The schedule a new agent gets from its horizon when none is chosen (D166, D195). */
export const HORIZON_SCHEDULES: Record<Horizon, ScanSchedule> = {
  short: { everyHours: 2, preOpen: false, postClose: false },
  medium: { everyHours: null, preOpen: true, postClose: true },
  long: { everyHours: null, preOpen: true, postClose: false },
};

/**
 * An agent's mandate (D165). Risk, horizon and style shape the prompt; the rest
 * is checked in code on every buy. Null or empty means no limit. Position and
 * cash limits are basis points of capital - cash plus holdings at cost (D171).
 */
export interface AgentMandate {
  riskLevel: number | null;
  horizon: Horizon | null;
  thesisStyle: ThesisStyle | null;
  maxPositionBps: number | null;
  cashBufferBps: number | null;
  maxHoldings: number | null;
  allowEtfs: boolean;
  marketCaps: MarketCap[];
  /** Names as `GET /universe/taxonomy` gives them; the server refuses others. */
  sectors: string[];
  industries: string[];
  etfCategories: string[];
  /** Never bought. There is no allow-list (D173). */
  blockedSymbols: string[];
}

/**
 * Where and when an agent's scheduled scans run. `enabled` is the
 * installation's switch (D71); `nextAt` is the next slot's start, null when
 * the agent cannot scan or the calendar could not be read.
 */
export interface AgentScheduling {
  enabled: boolean;
  nextAt: string | null;
}

/**
 * When an agent's scheduled scans run (D46, D195): during market hours every
 * `everyHours` hours from 10:00 New York (null: not during market hours), and
 * thirty minutes before the open and fifteen after the close, each on its own.
 * All three off is allowed: the agent scans only when asked.
 */
export interface ScanSchedule {
  everyHours: number | null;
  preOpen: boolean;
  postClose: boolean;
}

/**
 * An agent's topics (D413): at most this many, each at most this long. Migration
 * 0090's CHECK and the briefing hold the same numbers (`test_agent_topics.py`).
 */
export const MAX_TOPICS = 5;
export const MAX_TOPIC_LENGTH = 80;

/** Trades one scan may decide (D197, migration 0061's CHECK). Each is a proposal the user approves. */
export const MIN_DECISIONS_PER_SCAN = 1;
export const MAX_DECISIONS_PER_SCAN = 10;

/** What a new agent may decide per scan from its horizon (D197); with neither, the minimum. */
export const HORIZON_MAX_DECISIONS: Record<Horizon, number> = { short: 1, medium: 2, long: 3 };

/** Hours between market-hours scans: 1 runs six (10:00-15:00 New York), 6 runs one. */
export const MIN_SCAN_EVERY_HOURS = 1;
export const MAX_SCAN_EVERY_HOURS = 6;

/** The first market-hours scan, as hours and minutes after the 09:30 open: 10:00 New York. */
export const FIRST_MARKET_SCAN_AFTER_OPEN_MINUTES = 30;
/** A regular session, open to close: 09:30-16:00 New York. */
export const REGULAR_SESSION_MINUTES = 390;

/** Market-hours scans on a regular day: 10:00, then every `everyHours`, before the close. */
export function marketScansPerDay(everyHours: number | null): number {
  if (everyHours === null) return 0;
  const span = REGULAR_SESSION_MINUTES - FIRST_MARKET_SCAN_AFTER_OPEN_MINUTES;
  return Math.floor((span - 1) / (everyHours * 60)) + 1;
}

/** Scans a schedule runs on a regular trading day. */
export function scansPerDay(schedule: ScanSchedule): number {
  return marketScansPerDay(schedule.everyHours) + Number(schedule.preOpen) + Number(schedule.postClose);
}

/**
 * One scan's expected cost (D46): this agent's recent average, else the
 * installation's agents', else the cost measured on 2026-10-07 (§14.3).
 */
export interface ScanCostEstimate {
  microUsd: number;
  basis: 'agent' | 'installation' | 'measured';
}

export type AgentScanOutcome =
  | 'trade'
  | 'no_trade'
  | 'invalid_answer'
  | 'budget_reached'
  | 'step_limit'
  | 'failed'
  | 'rule_rejected'
  /** The user's own monthly safety limit was reached (D250; the name is the retired cap's). */
  | 'cap_reached'
  /** OpenRouter refused the user's own API key mid-scan (D207). */
  | 'own_key_failed'
  /** The user has no working key of their own, and nothing falls back (D245). */
  | 'own_key_required'
  /** OpenRouter refused a call because no credit was left, on whoever's key (D436). */
  | 'no_credit'
  /** OpenRouter refused the key or the request for another reason it would give again (D444). */
  | 'provider_refused';

/** One scan, as a row of the *Decisions* tab (D50). */
/** What started a scan: a person, the schedule, or a re-check of an expired proposal (D212). */
export type AgentScanTrigger = 'manual' | 'schedule' | 'refresh';

export interface AgentScanSummary {
  id: string;
  trigger: AgentScanTrigger;
  startedAt: string;
  finishedAt: string | null;
  /** Null while the scan is still running. */
  outcome: AgentScanOutcome | null;
  steps: number;
  costMicroUsd: number;
  model: string | null;
  /** What it decided (D197): kept trades first, then any it was refused, with why. */
  trades: AgentScanTrade[];
  /** Why the answer was refused, as the validator named it. */
  problems: string[];
  /** A pass that never quoted its cash above the buffer, even when sent back (D237). */
  cashUnjustified: boolean;
  error: string | null;
}

/** One trade of a scan's answer, with the proposal it became and the fill its approval wrote. */
export interface AgentScanTrade {
  decision: 'buy' | 'sell' | null;
  symbol: string | null;
  quantity: string | null;
  /** Its own reason, as the agent wrote it (D51: in the user's language). */
  thesis: string | null;
  /** Sells from the same answer whose proceeds this buy needs. */
  fundedBy: string[];
  /** Not proposed: `problems` says why. */
  refused: boolean;
  problems: string[];
  /** In its state now. */
  proposal: { id: string; state: ProposalState } | null;
  fillId: string | null;
}

/**
 * The rule-based review of an agent every few scans (D335-D338): what a rule
 * found, from the ledger and the scans, and the one setting it proposes to
 * change - or none, when it only reports. Nothing changes until the user
 * applies it; no model is asked.
 */
export const AGENT_REVIEW_RULES = ['idle_cash', 'fee_drag', 'benchmark_lag'] as const;

/**
 * A review every this many counted scans: two trading weeks at a new agent's
 * default of one scan a day, enough that one quiet day is not a pattern (D336).
 */
export const AGENT_REVIEW_EVERY_SCANS = 10;
export type AgentReviewRule = (typeof AGENT_REVIEW_RULES)[number];

export const AGENT_SUGGESTION_STATUSES = ['open', 'applied', 'dismissed', 'superseded', 'stale'] as const;
export type AgentSuggestionStatus = (typeof AGENT_SUGGESTION_STATUSES)[number];

/** The settings a suggestion may change, as the `agents` columns name them. */
export const SUGGESTION_SETTINGS = [
  'cash_buffer_bps',
  'market_caps',
  'risk_level',
  'max_decisions',
  'scan_every_hours',
  'max_position_bps',
  'allow_etfs',
] as const;
export type SuggestionSetting = (typeof SUGGESTION_SETTINGS)[number];

export type SuggestionValue = number | boolean | string[] | null;

/** One setting, from what it was when the review ran to what the rule proposes. */
export interface SuggestionChange {
  setting: SuggestionSetting;
  from: SuggestionValue;
  to: SuggestionValue;
}

/**
 * The figures a suggestion stands on, every one stored or computed from stored
 * rows (guideline 7). Money is minor units; shares of a total are basis points.
 */
export interface SuggestionEvidence {
  /** Counted scans in the window, and how many of them ended in a trade. */
  scans: number;
  tradeScans: number;
  /** The window's first scan, ISO. */
  since: string;
  currency: string;
  cashMinor?: number;
  depositsMinor?: number;
  /** Cash as a share of deposits (idle_cash). */
  cashShareBps?: number;
  /** Fees of the window's fills and their count (fee_drag). */
  feesMinor?: number;
  fills?: number;
  feeShareBps?: number;
  /** The agent against the shadow SPY since its first deposit (benchmark_lag, D115). */
  returnPct?: number;
  benchmarkReturnPct?: number;
  differencePts?: number;
  /** The last session the comparison is recorded for. */
  day?: string;
}

export interface AgentSuggestion {
  id: string;
  rule: AgentReviewRule;
  status: AgentSuggestionStatus;
  createdAt: string;
  evidence: SuggestionEvidence;
  change: SuggestionChange | null;
}

export interface AgentSuggestionsResponse {
  suggestions: AgentSuggestion[];
}

export interface AgentScansResponse {
  scans: AgentScanSummary[];
  /** Pass as `before` for the next older page; null when there is none. */
  nextBefore: string | null;
}

/** One step of a scan as stored (D15): the model's turn, or a tool's result. */
export type AgentScanStep =
  | { role: 'assistant'; text: string | null; toolCalls: { id: string; name: string; arguments: unknown }[] }
  | { role: 'tool'; callId: string; name: string; result: unknown }
  /** A buy the mandate refused, sent back to the model once (D170). */
  | { role: 'returned'; problems: string[] };

/**
 * What `POST /agents/:id/scans` answers: the AI service's result as it gave it
 * (snake_case, its wire), with the proposal the orchestrator wrote from it.
 */
export interface RunScanResult {
  scan_id: string;
  outcome: AgentScanOutcome;
  steps: number;
  cost_micro_usd: number;
  model: string | null;
  /** D197: the trades it decided, kept first, then any refused with why; or none and its reason. */
  answer: {
    trades?: { decision?: string | null; symbol?: string | null; quantity?: string | null; refused?: boolean }[];
    thesis?: string | null;
  } | null;
  error: string | null;
  /** One per kept trade, in the same order. */
  proposal_ids: string[];
}

/** A scan in full, when its row is expanded. */
export interface AgentScanDetail extends AgentScanSummary {
  briefing: unknown;
  transcript: AgentScanStep[];
  thesis: string | null;
}

export interface AgentsResponse {
  agents: AgentView[];
  /**
   * D72, D199: active simulated agents, and how many may be active at once -
   * null for the admin, who has no limit (D201). `total`: those not archived,
   * against `MAX_AGENTS_PER_USER_CEILING` (D202); null for the admin too.
   */
  agentLimit: { used: number; max: number | null; total: number | null };
}

/**
 * D72's bounds: the Admin page and migration 0047's CHECK agree on them. Also the
 * most simulated agents a user may keep that are not archived (D202, migration 0063).
 */
export const MAX_AGENTS_PER_USER_CEILING = 50;

/** The most the assistant's daily limit may be set to: migration 0052's CHECK, $100. */
export const ASSISTANT_DAILY_BUDGET_CEILING_MICRO_USD = 100_000_000;

/**
 * The most a monthly LLM cap may be: migration 0058's CHECK, $1,000. The cap is
 * retired (D279); the bound remains for the column and the approval button's token.
 */
export const LLM_CAP_CEILING_MICRO_USD = 1_000_000_000;

/** The most waiting sign-up requests the setting may allow at once: 0058's CHECK. */
export const MAX_PENDING_SIGNUPS_CEILING = 50;

/**
 * How strangers get in (D243, migration 0074): `automatic` once the email is
 * verified, under the daily limit; `approval` by the admin, after verification;
 * `closed`. 0074's CHECK enumerates the same.
 */
export const SIGNUP_MODES = ['automatic', 'approval', 'closed'] as const;
export type SignupMode = (typeof SIGNUP_MODES)[number];

/** The most new accounts *automatic* may let in a day: 0074's CHECK (D305). */
export const DAILY_NEW_ACCOUNTS_CEILING = 500;

/** The installation's settings on the Admin page (migrations 0047, 0052, 0058, 0074). */
export interface AdminSettingsResponse {
  maxAgentsPerUser: number;
  /** What one user's questions to the assistant may spend a day, integer micro-USD. */
  assistantDailyBudgetMicroUsd: number;
  /** Verified sign-up requests allowed to wait for the admin at once (D156, D259); 0 closes approval. */
  maxPendingSignups: number;
  signupMode: SignupMode;
  /** New accounts *automatic* lets in a day; beyond it they wait for the admin (D305). */
  dailyNewAccountsLimit: number;
  /**
   * Whether this installation can send mail at all (D258). Without it no
   * address can be verified, so nobody can sign up, whatever the mode.
   */
  emailConfigured: boolean;
  /**
   * A production installation whose privacy policy and terms are still
   * placeholders (D265, D344): *automatic* is held - a stored one admits
   * nobody, and the mode cannot be set to it. *Approval* works.
   */
  automaticSignupHeldForLegalText: boolean;
  updatedAt: string;
}

/** Any of the settings; what is left out is unchanged. */
export interface AdminSettingsInput {
  maxAgentsPerUser?: number;
  assistantDailyBudgetMicroUsd?: number;
  maxPendingSignups?: number;
  signupMode?: SignupMode;
  dailyNewAccountsLimit?: number;
}

/** One sign-up request on the Admin page (D188). Never a user's finances (D162). */
export interface SignupRequestView {
  userId: string;
  email: string;
  timezone: string;
  status: 'pending' | 'rejected';
  requestedAt: string;
}

export interface AdminSignupsResponse {
  pending: SignupRequestView[];
  rejected: SignupRequestView[];
}

/**
 * One account on the Admin page's user list (D162): operations only - status,
 * this month's spend, their key, last sign-in - never holdings, proposals, agents
 * or conversations.
 */
export interface AdminUserView {
  userId: string;
  email: string | null;
  role: 'user' | 'admin';
  status: 'active' | 'disabled';
  timezone: string;
  /**
   * This user's recorded calls this month, in their zone: the installation's key
   * for the admin, their own for everyone else (D245). Integer micro-USD.
   */
  spentThisMonthMicroUsd: number;
  /** Their own OpenRouter key (D206): none, working, or refused by OpenRouter. */
  ownKey: 'none' | 'valid' | 'failed';
  lastSignInAt: string | null;
  approvedAt: string | null;
}

export interface AdminUsersResponse {
  users: AdminUserView[];
}

/**
 * A one-time password the app made (D162, D239). Shown to the admin once, in
 * this answer only: stored hashed, never audited, never logged.
 */
export interface OneTimePasswordResponse {
  userId: string;
  password: string;
}

/**
 * What a decision on a request did. `applied` false when the request had
 * already left the state the decision starts from - decided from Telegram, or
 * by another tab - and `status` is where it is now.
 */
export interface SignupDecisionResponse {
  applied: boolean;
  status: 'pending' | 'active' | 'rejected' | 'disabled' | 'gone';
}

export type TradeSide = 'buy' | 'sell';

/**
 * A trade the user places by hand into a simulated agent's account (D21).
 *
 * `quantity` is a whole number of shares as a decimal string (guideline 4, D9).
 * Without `price` the trade fills at the live quote; with it, at that typed
 * price, flagged. `shownPriceMinor` is the live price the preview showed, which
 * the fill must stay within D3's range of; `idempotencyKey` makes a repeated
 * submit one fill.
 */
export interface TradeInput {
  symbol: string;
  side: TradeSide;
  quantity: string;
  /** A typed price in dollars, at most two decimals - the override of D21. */
  price?: string;
  shownPriceMinor?: number;
  idempotencyKey?: string;
}

/** Something the user should see before confirming, which does not block the trade. */
export interface TradeWarning {
  kind: 'typed_price_far_from_quote';
  /** Signed distance of the typed price from the reference, in basis points. */
  deviationBps: number;
  referencePriceMinor: number;
  referenceAsOf: string;
}

/** What a trade would do, computed exactly as the fill would be. Nothing is written. */
export interface TradePreview {
  symbol: string;
  name: string | null;
  side: TradeSide;
  quantity: string;
  priceSource: 'quote' | 'user';
  priceMinor: number;
  /** When the quote was observed, and its provider delay; null for a typed price. */
  quoteAsOf: string | null;
  quoteDelaySeconds: number | null;
  notionalMinor: number;
  feeMinor: number;
  /** The signed change to cash: negative on a buy. */
  cashChangeMinor: number;
  cashMinor: number;
  cashAfterMinor: number;
  /** Cash set aside by other approved buys still waiting to fill (D428); 0 when none. */
  reservedCashMinor: number;
  heldQuantity: string;
  heldAfterQuantity: string;
  /** Shares of this symbol set aside by other approved sells still waiting to fill (D428). */
  reservedQuantity: string;
  currency: string;
  warnings: TradeWarning[];
}

/** One recorded trade, as the ledger holds it. */
export interface FillView {
  id: string;
  symbol: string;
  side: TradeSide;
  quantity: string;
  priceMinor: number;
  notionalMinor: number;
  feeMinor: number;
  currency: string;
  priceSource: 'quote' | 'user';
  quoteAsOf: string | null;
  quoteDelaySeconds: number | null;
  source: 'manual_user_override' | 'agent';
  createdAt: string;
}

/**
 * A simulated agent's account: cash, what it holds, and how it stands (D6).
 * `netWorthMinor` is cash plus market value; `pnlMinor` is net worth minus
 * every deposit. Both are null when any holding is unpriced - never a partial
 * figure that reads as complete (guideline 7).
 */
export interface AgentAccountResponse {
  currency: string;
  cashMinor: number;
  /** Of `cashMinor`, what approved buys waiting to fill have set aside (D428); 0 when none. */
  reservedCashMinor: number;
  /** The opening deposit and every top-up: what the agent was given. Equals its budget. */
  depositsMinor: number;
  holdingsValueMinor: number | null;
  netWorthMinor: number | null;
  pnlMinor: number | null;
  pnlPct: number | null;
  /** Every fee its fills paid: IBI's, by the published rate (D136). */
  feesPaidMinor: number;
  portfolio: PortfolioResponse;
}

/** One movement of an agent's cash, with the balance it left (D31). */
export interface ActivityEntry {
  id: string;
  /**
   * `adjustment`: the real portfolio's cash set to what the broker shows (D330);
   * `withdrawal`, `income`, `charge`: the real portfolio's only (D340).
   */
  kind: 'opening_deposit' | 'top_up' | 'buy' | 'sell' | 'adjustment' | 'withdrawal' | 'income' | 'charge';
  /** Signed: a buy is negative, its fee included. */
  amountMinor: number;
  balanceAfterMinor: number;
  createdAt: string;
  /** The trade behind a buy or sell; null for a deposit. */
  fill: FillView | null;
}

export interface ActivityResponse {
  currency: string;
  entries: ActivityEntry[];
}

/** Add cash to an agent: `amount` in dollars, at most two decimals, like a budget. */
export interface TopUpInput {
  amount: string;
}

export interface TradeResult {
  fill: FillView;
  /** False when this idempotency key had already filled: the same fill, returned again. */
  created: boolean;
  cashMinor: number;
  heldQuantity: string;
}

export interface FillsResponse {
  fills: FillView[];
}

// --- Agent performance (Stage 3, PR 7; D24, D36-D42) ----------------------------

/**
 * One trading day's close: the agent's net worth and what the same deposits
 * would be worth in SPY. Either is null when a price that day is missing - an
 * unavailable figure, never a partial one (§5.4).
 */
export interface PerformancePoint {
  /** The session's date, New York (YYYY-MM-DD). */
  day: string;
  netWorthMinor: number | null;
  benchmarkMinor: number | null;
  /** Every deposit made before this close - what both lines were given. */
  depositsMinor: number;
}

/** The agent against the shadow SPY at the latest close (D24): both returns are P&L over deposits. */
export interface PerformanceComparison {
  day: string;
  depositsMinor: number;
  netWorthMinor: number | null;
  pnlMinor: number | null;
  returnPct: number | null;
  benchmarkMinor: number | null;
  benchmarkPnlMinor: number | null;
  benchmarkReturnPct: number | null;
  /** The agent's return minus SPY's, in percentage points. */
  differencePts: number | null;
}

/** The agent's own decisions over one rolling window (D39-D41). */
export interface ScoreWindow {
  days: number;
  /** Agent fills, buys and sells, inside the window. */
  decisions: number;
  /** Agent sells inside the window that sold shares the agent itself bought. */
  sells: number;
  /** Of those, the ones with a profit after fees. Break-even is not a win. */
  wins: number;
  winRatePct: number | null;
  realisedPnlMinor: number;
}

export interface AgentScore {
  /** Every fill the agent decided, ever. Zero until Stage 4: manual trades are never scored. */
  agentDecisions: number;
  windows: ScoreWindow[];
  /** What the agent's own book still holds, at the latest close; null when unpriced. */
  unrealisedPnlMinor: number | null;
}

export interface AgentPerformanceResponse {
  currency: string;
  benchmarkSymbol: string;
  series: PerformancePoint[];
  /** Null until the first close after the opening deposit. */
  comparison: PerformanceComparison | null;
  /** Deposits made after the latest close: in neither line until the next one. */
  pendingDepositsMinor: number;
  score: AgentScore;
}

/** A new simulated agent. `budget` is a decimal string, like every amount a user types. */
export interface AgentInput {
  name: string;
  budget: string;
  persona?: string | null;
  /** Fields left out take their no-limit default. */
  mandate?: Partial<AgentMandate>;
  /** What it follows (D412); left out, none. */
  topics?: string[];
  /** When left out, the horizon's schedule (D166), else pre-open. */
  scanSchedule?: ScanSchedule;
  /** When left out, the horizon's (D197), else 1. */
  maxDecisions?: number;
  /** D200: left out, active; paused at the limit, which is never refused. */
  state?: 'active' | 'paused';
}

export interface AgentPatchInput {
  name?: string;
  budget?: string;
  persona?: string | null;
  state?: AgentState;
  /** Dollars and cents a day (D45). */
  llmBudget?: string;
  scanSchedule?: ScanSchedule;
  maxDecisions?: number;
  /** Fields given replace the stored ones; fields left out stay as they are. */
  mandate?: Partial<AgentMandate>;
  /** Replaces the stored list; left out, it stays. */
  topics?: string[];
}

export interface PortfolioResponse {
  summary: PortfolioSummary;
  holdings: HoldingView[];
  allocationByInstrument: AllocationSlice[];
  allocationByAssetClass: AllocationSlice[];
}

// --- Consolidated holdings (multi-agent Stage 3, PR 6) -------------------------

/**
 * One agent's holding of one instrument, inside a consolidated row. The real
 * portfolio's carries its holding id (it can be edited); a simulated agent's
 * changes only by a trade, on its own page (D35).
 */
export interface ConsolidatedPosition {
  agentId: string;
  /** The stored name; a client names the primary from its own catalogue. */
  agentName: string;
  isPrimary: boolean;
  state: AgentState;
  holdingId: string;
  quantity: string;
  /** Per unit, in `costCurrency`. */
  costBasisMinor: number | null;
  costCurrency: string;
  valueMinor: number | null;
  costMinor: number | null;
  pnlMinor: number | null;
  pnlPct: number | null;
}

/** What one side - real or simulated - holds of an instrument. Never summed with the other. */
export interface ConsolidatedSide {
  quantity: string;
  /** Null when the instrument is unpriced: a value is never invented (guideline 7). */
  valueMinor: number | null;
}

/** One instrument across the real portfolio and every non-archived agent (§4.3). */
export interface ConsolidatedRow {
  instrument: Instrument;
  quote: QuoteInfo | null;
  /** Null when the real portfolio does not hold it. */
  real: ConsolidatedSide | null;
  /** Every simulated agent's holding of it together; null when none holds it. */
  simulated: ConsolidatedSide | null;
  /** The real portfolio first, then the agents in the order the agents list shows them. */
  positions: ConsolidatedPosition[];
}

/**
 * A simulated agent's standing, as the account endpoint computes it (D6): net
 * worth and P&L are null when any of its holdings is unpriced (decision 111).
 */
export interface SimulatedAgentStanding {
  agentId: string;
  name: string;
  state: AgentState;
  currency: string;
  cashMinor: number;
  depositsMinor: number;
  holdingsValueMinor: number | null;
  netWorthMinor: number | null;
  pnlMinor: number | null;
  pnlPct: number | null;
  unpricedSymbols: string[];
  /** Its holdings, valued exactly as the real portfolio's are: the dashboard's four cards (D231). */
  summary: PortfolioSummary;
}

/**
 * Every simulated agent together. `netWorthMinor` is null when any agent's net
 * worth is - a total that left a position out would read as complete
 * (decision 111). `summary` is their holdings, which the dashboard's cards add
 * to the real portfolio's under *All* (D231).
 */
export interface SimulatedTotals {
  agentCount: number;
  cashMinor: number;
  holdingsValueMinor: number | null;
  netWorthMinor: number | null;
  unpricedSymbols: string[];
  /** Every agent's holdings summed, by `combineSummaries` (D231). */
  summary: PortfolioSummary;
}

/**
 * An agent's buy or sell waiting for the user, shown beside its ticker in the
 * consolidated view (D35, D63) - or, when nobody holds the ticker yet, in a
 * list above it. Only a simulated agent proposes trades (D1).
 */
export interface ConsolidatedPendingTrade {
  proposalId: string;
  agentId: string;
  agentName: string;
  side: 'buy' | 'sell';
  symbol: string;
  quantity: string;
  /** The price the agent decided at (D47); the live one is shown by *Approve*. */
  agentPriceMinor: number;
  currency: string;
  expiresAt: string;
}

export interface ConsolidatedHoldingsResponse {
  currency: string;
  /** The real portfolio's summary, exactly as `/portfolio` computes it. */
  real: PortfolioSummary;
  simulated: SimulatedTotals;
  /** Non-archived simulated agents; a paused one is here, badged (D18). */
  agents: SimulatedAgentStanding[];
  rows: ConsolidatedRow[];
  /** Pending trade proposals of the agents above, soonest to expire first. */
  pendingTrades: ConsolidatedPendingTrade[];
}

// --- Snapshots ---------------------------------------------------------------

/**
 * One stored day of the equity curve. Snapshots are historical facts: they are
 * written once and never recomputed, so each row carries how complete the
 * pricing was at the time. A consumer that charts or analyses the series must
 * treat a `degraded` point as approximate rather than as a real move.
 */
export interface PortfolioSnapshot {
  /** Calendar date in the user's timezone, ISO 8601 (YYYY-MM-DD). */
  asOf: string;
  totalMinor: number;
  costMinor: number;
  currency: string;
  /** Holdings held on `asOf`, priced or not. */
  holdingsCount: number;
  /** Of those, how many contributed to `totalMinor`; a lower number understates it. */
  pricedCount: number;
  /** True when any holding was unpriced or any quote was stale. */
  degraded: boolean;
}

export interface SnapshotsResponse {
  /** Oldest first, so the series can be charted as returned. */
  snapshots: PortfolioSnapshot[];
}

// --- One holding -------------------------------------------------------------

/**
 * One day's close of an instrument, from stored prices only: the last real
 * observation of that UTC day - exactly the series the analysis rules read, so
 * a chart of it shows the prices a finding was computed from.
 */
export interface DailyClose {
  /** The UTC calendar day, YYYY-MM-DD. */
  day: string;
  priceMinor: number;
  currency: string;
  /** When the price that closed the day was observed, ISO 8601 UTC. */
  asOf: string;
}

export interface HoldingHistoryResponse {
  holdingId: string;
  symbol: string;
  /** How far back the series was asked for, in days. */
  days: number;
  /** Oldest first. A day with no stored price is absent, never filled. */
  closes: DailyClose[];
}

export interface HoldingNewsResponse {
  holdingId: string;
  symbol: string;
  /** The window the articles were published in, in days. */
  days: number;
  /** The newest articles in the window, at most a page of them. */
  articles: NewsArticle[];
  /** How many articles the window holds in all, so a page never reads as the whole week. */
  total: number;
  /**
   * The latest finished news collection, so an empty `articles` can say which
   * empty it is: a quiet week (`ok`) or news the app could not get (`degraded`,
   * `failed`). Null when news has never been collected.
   */
  collection: NewsCollectionState | null;
}

// --- Import (FLOWS.md F1) ----------------------------------------------------

export type ImportRowStatus = 'ok' | 'ambiguous' | 'unresolved' | 'invalid' | 'duplicate';

export interface ImportRowIssue {
  field: string;
  message: string;
}

export interface ImportRow {
  /** 1-based row number in the uploaded file, so errors point at something real. */
  line: number;
  raw: Record<string, string>;
  status: ImportRowStatus;
  symbol: string | null;
  resolvedInstrument: Omit<Instrument, 'id'> | null;
  candidates: Omit<Instrument, 'id'>[];
  quantity: string | null;
  costBasisMinor: number | null;
  currency: string;
  openedAt: string | null;
  notes: string | null;
  issues: ImportRowIssue[];
}

export interface ImportPreview {
  /** Opaque token identifying this parsed-but-not-committed upload. */
  previewId: string;
  filename: string;
  rows: ImportRow[];
  counts: Record<ImportRowStatus, number>;
  expiresAt: string;
}

export type ImportMode = 'merge' | 'replace';

export interface ImportCommitRequest {
  previewId: string;
  mode: ImportMode;
  /** Rows to import, by `line`. Omitted rows are skipped. */
  lines: number[];
  /** Chosen symbol per line, for rows the user disambiguated. */
  symbolOverrides?: Record<number, string>;
}

export interface ImportCommitResult {
  created: number;
  updated: number;
  skipped: number;
  failed: { line: number; message: string }[];
}

// --- Holdings CRUD -----------------------------------------------------------

export interface HoldingInput {
  symbol: string;
  quantity: string;
  costBasis?: string | null;
  currency?: string;
  openedAt?: string | null;
  notes?: string | null;
}

// --- The real portfolio's cash (D328-D330) -----------------------------------

/**
 * The main portfolio's cash at the broker, as the user entered it. `unset`
 * until they do: never shown as $0, which would be a figure nobody gave.
 */
export type PrimaryCashResponse =
  | { state: 'unset' }
  | {
      state: 'open';
      currency: string;
      cashMinor: number;
      /**
       * Net deposits: the opening cash and every deposit, less every withdrawal
       * (D340). Below zero once more was taken out than put in (D341).
       */
      depositsMinor: number;
      /** What the holdings already held had cost when the cash was set (D329). */
      openingHoldingsCostMinor: number;
      /** Money put in: the deposits plus what was already invested. */
      investedMinor: number;
      feesPaidMinor: number;
      /** Dividends and interest recorded as income: gain, not deposits (D340). */
      incomeMinor: number;
      /** Broker charges and taxes, as a positive amount: loss, not withdrawals (D340). */
      chargesMinor: number;
    };

/** An amount in the currency's major units, as typed: "1250.50". */
export interface PrimaryCashInput {
  amount: string;
}

/** What a movement of the real portfolio's cash is (D340), in the form's order. */
export const PRIMARY_MOVEMENT_TYPES = ['deposit', 'withdrawal', 'income', 'charge'] as const;
export type PrimaryMovementType = (typeof PRIMARY_MOVEMENT_TYPES)[number];

/** One movement: what it is, and its amount as typed - always positive. */
export interface PrimaryCashMovementInput {
  type: PrimaryMovementType;
  amount: string;
}

// --- Instrument lookup (D324) -----------------------------------------------

/** One listing offered while typing a symbol. `exchange` is the venue as its source names it. */
export interface InstrumentSuggestion {
  symbol: string;
  name: string | null;
  assetClass: AssetClass;
  exchange: string | null;
}

/** Every instrument the installation knows: fetched once, filtered in the browser. */
export interface InstrumentDirectoryResponse {
  instruments: InstrumentSuggestion[];
}

/** A market-data search, asked only when the directory has no match. */
export interface InstrumentSearchResponse {
  query: string;
  matches: InstrumentSuggestion[];
}

/** The latest price for a symbol, to prefill a holding's cost; null when none is known. */
export interface InstrumentQuoteResponse {
  symbol: string;
  priceMinor: number | null;
  currency: string | null;
  asOf: string | null;
}

// --- Auth --------------------------------------------------------------------

export type UserRole = 'user' | 'admin';

export interface SessionUser {
  id: string;
  /** What the user signs in with; null only for a user never given one. */
  email: string | null;
  baseCurrency: string;
  timezone: string;
  /** Display only: the server re-reads the role on every `/admin/*` request. */
  role: UserRole;
  /**
   * The interface language, from `user_settings`. Sent with the session so the
   * first screen after a sign-in or a reload is already in it - read from the
   * settings page instead, every page would draw in English first.
   */
  language: UiLanguage;
  /**
   * The admin set a one-time password (D162): the app shows nothing but the
   * password change, and the server refuses everything else until it is done.
   */
  mustChangePassword: boolean;
  /** An address change waiting for its link (D259); the sign-in address is still `email`. */
  pendingEmail: string | null;
  /**
   * The current legal version (D265) this account has not accepted, or null:
   * the app shows nothing but the acceptance until it is, and the server
   * refuses everything else but export and deletion.
   */
  legalAcceptanceRequired: string | null;
}

/**
 * One signed-in device in Settings' list (D261, D294). Browser and OS are read
 * from the user agent by the server, in English (they are product names), and
 * null where none was found. There is no place: that needs a GeoIP database
 * (D261).
 */
export interface SessionDevice {
  id: string;
  browser: string | null;
  os: string | null;
  deviceType: 'desktop' | 'mobile' | 'tablet' | null;
  signedInAt: string;
  lastSeenAt: string;
  /** Fixed at sign-in and never extended (D295). */
  expiresAt: string;
  ipAddress: string | null;
  /** The session this request came in on: signed out from the menu, not from the list (D296). */
  current: boolean;
}

/** `GET /account/sessions`: the user's unexpired sessions, most recently used first. */
export interface SessionDeviceList {
  sessions: SessionDevice[];
}

/** `POST /account/sessions/sign-out-others` (D296): how many sessions ended. */
export interface SignOutOthersResponse {
  ended: number;
}

/**
 * A request to join the installation (D156). The zone is the browser's
 * (D163) and the language the page was shown in, so the account's first
 * screen after approval is already in it.
 */
export interface SignupInput {
  email: string;
  password: string;
  timezone: string;
  language: UiLanguage;
  /**
   * The legal version (D265) the person agreed to by ticking the box: required
   * once a version exists, and refused unless it is still the current one.
   */
  acceptedLegalVersion?: string;
}

/**
 * The one answer signup gives (D185): `received` whether the email was new,
 * already waiting, rejected or an account - a mail reaches the address either
 * way (D303) - and `closed` while sign-up is closed, which says nothing about
 * any account.
 */
export interface SignupResponse {
  outcome: 'received' | 'closed';
}

/** `POST /auth/verify`: a link from an email, by its token (D259, D260). */
export interface VerifyEmailInput {
  token: string;
}

/**
 * What a verification link did. `activated`: *automatic* let the account in.
 * `awaiting_approval`: verified, and waiting for the admin (approval mode, or
 * past the daily limit). `email_changed`: a new address confirmed.
 * `email_taken`: another account took that address meanwhile. `expired`,
 * `used` and `invalid` change nothing.
 */
export interface VerifyEmailResponse {
  outcome:
    | 'activated'
    | 'awaiting_approval'
    | 'email_changed'
    | 'email_taken'
    | 'expired'
    | 'used'
    | 'invalid'
    /** A sign-up's link needs that sign-up's password (D309); the link still works. */
    | 'wrong_password'
    /** Sign-up is closed or approval's queue is full; the link still works until it expires. */
    | 'signup_full';
}

/** The providers someone can sign in with (D262, D376); migration 0083's CHECK lists the same. */
export const OAUTH_PROVIDERS = ['google'] as const;
export type OAuthProviderName = (typeof OAUTH_PROVIDERS)[number];

/**
 * Where a sign-in through Google ended (D262, D263, D314): the
 * callback sends the browser back with `?oauth=<outcome>`, and the page says
 * what it means.
 */
export const OAUTH_OUTCOMES = [
  'signed_in',
  // Signed in, and the sign-in cancelled the account's pending deletion (D264).
  'restored',
  'pending',
  'closed',
  'unverified_email',
  'not_active',
  // An account exists at the address, and is linked from its Settings after a password sign-in.
  'link_from_settings',
  // The same, for the admin, who is never linked automatically (D314).
  'admin_link_from_settings',
  'linked',
  'already_linked',
  'taken',
  'failed',
] as const;
export type OAuthOutcome = (typeof OAUTH_OUTCOMES)[number];

/** `GET /auth/identities`: the providers linked to this account (D263). */
export interface LinkedIdentity {
  provider: OAuthProviderName;
  email: string | null;
  linkedAt: string;
}

/** `POST /auth/reset` (D260, D312): what a reset link did. */
export interface ResetPasswordResponse {
  outcome: 'reset' | 'expired' | 'used' | 'invalid';
}

/**
 * `POST /auth/verify/resend` (D306): the same email and password as a sign-in.
 * Only the right password to an unverified request sends a new link.
 */
export interface ResendVerificationInput {
  email: string;
  password: string;
}

// --- Admin (M8) --------------------------------------------------------------

export interface AdminRun {
  id: string;
  /** Null for a run that belongs to the installation rather than to an account. */
  userId: string | null;
  kind: string;
  runKey: string;
  trigger: string;
  status: string;
  startedAt: string;
  finishedAt: string | null;
}

export interface AdminRunsResponse {
  runs: AdminRun[];
}

/** One admin action, as recorded before it ran. The table is append-only. */
export interface AdminAuditEntry {
  id: string;
  adminUserId: string;
  /** `METHOD /path`, e.g. `POST /admin/universe/rescreen`. */
  action: string;
  detail: unknown;
  /** The address the nearest proxy saw, or null when there was none to trust. */
  ipAddress: string | null;
  requestId: string | null;
  occurredAt: string;
}

export interface AdminAuditResponse {
  entries: AdminAuditEntry[];
}

export type UniverseGapKind = 'universe_gap_missing_ticker';

/**
 * One gap, counted. A missing ticker's `detail` says the symbol, where it was
 * named and why the universe lacks it (`gap`: `outside_screen` with the `rule`,
 * `not_in_universe`, or `unpriced`).
 */
export interface UniverseGap {
  id: string;
  kind: UniverseGapKind;
  userId: string | null;
  detail: Record<string, unknown>;
  occurrences: number;
  firstSeenAt: string;
  lastSeenAt: string;
  /**
   * The listing's profile now, for a missing ticker: `on_demand` once it has
   * been described for the user who named it, `screened` once a rescreen has
   * admitted it, `listed` once the daily new-listings screen has (either closes
   * the gap). Null when it has none.
   */
  profile: 'screened' | 'listed' | 'on_demand' | 'dropped' | null;
}

export interface UniverseGapsResponse {
  gaps: UniverseGap[];
}

/** One reason some of the snapshot's rows are not in the database, and how many. */
export interface UniverseDifference {
  reason: string;
  count: number;
}

/**
 * One count the snapshot and the database should agree on. `inSnapshot` is
 * what the last load read; `inDatabase` is what the database holds now.
 * `explained` are the loader's own reasons for the difference, and
 * `unexplained` is what is left - zero when every row is accounted for.
 */
export interface UniverseReconciliation {
  what: 'members' | 'etf_holdings';
  inSnapshot: number;
  inDatabase: number;
  explained: UniverseDifference[];
  unexplained: number;
}

export interface UniverseStatusResponse {
  /** Null until the loader has run since M8 PR 4: there is nothing to reconcile against. */
  lastLoad: {
    loadedAt: string;
    snapshotAsOf: string;
    source: string;
    /** The snapshot manifest's own counts, as the loader read them. */
    manifestCounts: Record<string, number>;
  } | null;
  database: {
    profiles: number;
    equities: number;
    etfs: number;
    embedded: number;
    etfHoldings: number;
    /** Profiles fetched for listings users named; not members, never compared with the snapshot. */
    onDemand: number;
    /**
     * Members the daily new-listings screen admitted since the snapshot (migration 0088):
     * searched and tradable like `profiles`, never compared with the snapshot.
     */
    listed: number;
    /** Former members a later snapshot no longer holds; kept, never searched. */
    dropped: number;
    /**
     * Companies on their way to an IPO, from SEC filings (migration 0089): filed,
     * amended, registered or priced in the last 30 days. Not members.
     */
    upcomingIpos: number;
  };
  reconciliation: UniverseReconciliation[];
}

/** One industry or ETF category, and how many screened instruments it covers. */
export interface TaxonomyEntry {
  name: string;
  instruments: number;
}

/**
 * A Yahoo sector: the equity industries filed under it, and the ETF categories
 * mapped onto it (D164). `instruments` is the sum of both.
 */
export interface TaxonomySector {
  name: string;
  instruments: number;
  industries: TaxonomyEntry[];
  etfCategories: TaxonomyEntry[];
}

/**
 * What the "Sectors & industries" picker offers: only classifications the
 * screened universe holds, so no selection can match nothing. Empty until the
 * universe loader has run since migration 0056.
 */
export interface UniverseTaxonomyResponse {
  sectors: TaxonomySector[];
  /** ETF categories that are not about one sector ("Large Blend", "Muni National Long"). */
  etfCategories: TaxonomyEntry[];
  /** When the newest row last changed; null while the table is empty. */
  updatedAt: string | null;
}

/**
 * The answer to "rescreen now" (decision 90). `running`: claimed and handed to
 * the AI service, which finishes the run - follow it in the runs list.
 * `skipped`: already claimed today, another rescreen still running, or this
 * installation cannot rescreen; `reason` says which.
 */
export type RescreenStartResponse =
  | { status: 'running'; runId: string; runKey: string }
  | { status: 'skipped'; runId: string | null; runKey: string; reason: string };

/** What happened on the wire when a model was asked (decision 87). */
export type LlmCallOutcome = 'ok' | 'provider_error' | 'budget_exhausted' | 'no_provider';

/**
 * The asking code's judgement of what came back. `not_judged` is a completion
 * nobody gave a verdict on - a call that returned nothing to judge, or a call
 * site that stopped between the call and its verdict.
 */
export type LlmCallVerdict =
  | 'accepted'
  | 'malformed'
  | 'unsourced_figures'
  | 'empty_completion'
  | 'degenerate_completion'
  | 'not_judged';

export interface LlmModelUsage {
  /** Null for a call refused before any model was chosen. */
  model: string | null;
  calls: number;
  /** OpenRouter's `:free` route: it bills nothing, so a zero cost is the price, not a gap. */
  free: boolean;
}

/** One agent's calls over the window. Money is integer micro-USD (guideline 3). */
/** Whose key paid for a call (D209, D363): the installation's, or the user's own. */
export type LlmPayer = 'installation' | 'ownKey';

/** Calls and their cost, split by who paid (D363). */
export type LlmPayerSplit = Record<LlmPayer, { calls: number; costMicroUsd: number }>;

export interface LlmPurposeSummary {
  /** What the calls were for: `narration` or `ask` (`llm_calls.purpose`). */
  purpose: string;
  calls: number;
  outcomes: Record<LlmCallOutcome, number>;
  verdicts: Record<LlmCallVerdict, number>;
  /** Over the calls that reached a provider; null when none did. */
  latency: { sample: number; p50Ms: number; p95Ms: number } | null;
  promptTokens: number;
  completionTokens: number;
  costMicroUsd: number;
  /** `calls` and `costMicroUsd` again, split by payer. */
  byPayer: LlmPayerSplit;
  models: LlmModelUsage[];
}

/**
 * One reason a narration came out as it did, counted twice: once from the
 * explanations stored, once from the calls recorded. Narration makes exactly
 * one call per stored explanation, so the two should agree.
 */
export interface NarrationReconciliationRow {
  /** An `observations.fallback_reason`; `none` means the model wrote it. */
  reason: string;
  explanations: number;
  calls: number;
}

export interface LlmCallSummary {
  id: string;
  purpose: string;
  model: string | null;
  outcome: LlmCallOutcome;
  /** Null when the call returned nothing to judge (any outcome but `ok`). */
  verdict: LlmCallVerdict | null;
  /** The provider's error, cut short; never the prompt or the completion. */
  error: string | null;
  latencyMs: number;
  promptTokens: number;
  completionTokens: number;
  costMicroUsd: number;
  paidBy: LlmPayer;
  startedAt: string;
}

export interface LlmPanelResponse {
  window: { days: number; since: string };
  /** The oldest call still held (they are kept for a limited time); null when none is. */
  firstCallAt: string | null;
  /** Every purpose's calls over the window, split by payer (D363). */
  byPayer: LlmPayerSplit;
  purposes: LlmPurposeSummary[];
  /** Stored explanations over the whole window, by fallback reason - the longer record. */
  narrationFallbacks: { reason: string; count: number }[];
  /** From whichever is later, the window's start or the first recorded call; null with no calls. */
  reconciliation: { since: string; rows: NarrationReconciliationRow[] } | null;
  recent: LlmCallSummary[];
}

/**
 * `GET /admin/llm/credits`: the installation's provider balance, which pays for
 * shared work and for the admin's calls when the admin has no key of their own (D363).
 */
export interface AdminLlmCreditsResponse {
  provider: string;
  /** The provider account in USD, decimal strings; null when it reports none or could not be read. */
  credits: { purchasedUsd: string; usedUsd: string; remainingUsd: string } | null;
  /** The installation's key's last hourly reading (D442); null before the first. */
  watch: CreditWatchReading | null;
}

/** One hourly credit reading of a key (D439), as the Admin page shows it. Money in micro-USD. */
export interface CreditWatchReading {
  /** ISO 8601 UTC. */
  readAt: string;
  /** `unreadable`: OpenRouter could not be read then, and every figure is null. */
  outcome: 'ok' | 'unreadable';
  /** Null when the key has no limit of its own. */
  keyLimitMicroUsd: number | null;
  keyRemainingMicroUsd: number | null;
  accountRemainingMicroUsd: number | null;
  /** The lower of the key's and the account's. */
  remainingMicroUsd: number | null;
  binding: CreditWarningBinding | null;
  paceMicroUsdPerDay: number | null;
  /** `readings`: usage the hourly readings saw grow; `calls`: this app's own calls, before a day of readings. */
  paceBasis: 'readings' | 'calls' | null;
  /** A decimal string; null when nothing was spent or the read failed. */
  daysLeft: string | null;
}

// --- The Admin page's Keys tab (D251, D288) ----------------------------------

/** What a provider key serves here; `telegram` is the orchestrator's own. */
export type InstallationKeyServes = 'llm' | 'embeddings' | 'market_data' | 'news' | 'telegram';

/** One provider key: status, never its value. */
export interface InstallationKeyView {
  /** The variable it is set in, e.g. `OPENROUTER_API_KEY`. */
  name: string;
  provider: string;
  isSet: boolean;
  serves: InstallationKeyServes[];
  /** Why nothing uses it now; null when something does. */
  unused: 'no_adapter' | 'not_chosen' | null;
  testable: boolean;
  /** The last error a real call met, redacted; null when none is recorded. */
  lastError: { at: string; message: string } | null;
}

/** `GET /admin/keys`. */
export interface InstallationKeysView {
  keys: InstallationKeyView[];
}

/** `POST /admin/keys/:name/test`. */
export interface InstallationKeyTestView {
  ok: boolean;
  detail: string | null;
  checkedAt: string;
}

// --- A user's own model choice (M10 PR 6, D244, D283-D286) -------------------

/** The two scopes a user chooses beside each agent: Ask, and explanations (narration). */
export const USER_LLM_SCOPES = ['assistant', 'explain'] as const;
export type UserLlmScope = (typeof USER_LLM_SCOPES)[number];

/** What a model is chosen for: Ask, explanations, or an agent's scans. */
export type LlmModelUse = UserLlmScope | 'agent';

/** A model from OpenRouter's list, filtered (D283). Its id and name are data, not copy. */
export interface ListedModelView {
  id: string;
  name: string;
  /** USD per million tokens, decimal strings. */
  promptUsdPerMtok: string;
  completionUsdPerMtok: string;
  /** The uses it was measured on (D285, D380). */
  testedFor: LlmModelUse[];
  /** One agent scan at the installation's measured basis (D46), integer micro-USD. */
  scanEstimateMicroUsd: number;
}

/** What was chosen, what the next call runs on, and whether that is a fallback (D284). */
export interface ModelResolutionView {
  saved: string | null;
  effective: string | null;
  fallback: boolean;
}

/** `GET /settings/llm-models`: the same for every user, the admin included (D360). */
export interface ModelChoicesResponse {
  /** False unless the installation runs on OpenRouter: nothing can be chosen. */
  choosable: boolean;
  /** False while OpenRouter's list has never been read; a saved model is then used as it is. */
  live: boolean;
  /** What each use runs on when nothing is chosen: its first tested model (D380). */
  defaultModels: Record<LlmModelUse, string>;
  models: ListedModelView[];
  choices: Record<UserLlmScope, ModelResolutionView>;
  /** Every agent that scans, oldest first. */
  agents: (ModelResolutionView & { agentId: string; name: string })[];
}

/** `PUT /settings/llm-models/:scope` and `PUT /agents/:id/model`; null is "not chosen". */
export interface ModelChoiceInput {
  model: string | null;
}

/**
 * What a reset may erase, one checkbox each (migration 0045, task 18). The
 * migration's `RESET_GROUPS` is tested against this list.
 */
export const ACCOUNT_RESET_GROUPS = ['main_portfolio', 'agents_trading'] as const;
export type AccountResetGroup = (typeof ACCOUNT_RESET_GROUPS)[number];

/** Typed to confirm a reset; the same word in every language, so it never depends on a translation. */
export const ACCOUNT_RESET_CONFIRMATION = 'RESET';

/** `POST /admin/account/reset`. */
export interface AccountResetInput {
  groups: AccountResetGroup[];
  confirm: string;
}

export interface AccountResetResponse {
  /** The backup's id in `account_resets`. */
  resetId: string;
  groups: AccountResetGroup[];
  /** Rows erased, per table. */
  erased: Record<string, number>;
}

/** Typed to confirm deleting the account (D264); like the reset's word, the same in every language. */
export const ACCOUNT_DELETION_CONFIRMATION = 'DELETE';

/** Days between asking to delete the account and its erase; signing in before then cancels it (D264). */
export const ACCOUNT_DELETION_GRACE_DAYS = 7;

/**
 * `GET /account/deletion`: how this account confirms a deletion (D264). With a
 * password, the password; an account that only signs in through Google
 * signs in again, and `recentSignIn` says whether this session is
 * recent enough to count.
 */
export interface AccountDeletionCheck {
  confirmWith: 'password' | 'recent_sign_in';
  recentSignIn: boolean;
  /** Minutes a sign-in counts as recent. */
  recentSignInMinutes: number;
  /** False for the admin, who runs the installation and cannot delete it from Settings. */
  allowed: boolean;
  graceDays: number;
}

/** `POST /account/deletion`. `password` is required when the account has one. */
export interface AccountDeletionInput {
  confirm: string;
  password?: string;
}

/** The account is closed and every session ended; it is erased on `deletionDueAt` unless signed in to first. */
export interface AccountDeletionResponse {
  deletionDueAt: string;
}

/** `POST /auth/login`: the user, and whether this sign-in cancelled a pending deletion (D264). */
export interface LoginResponse extends SessionUser {
  deletionCancelled: boolean;
}

export interface ApiError {
  error: string;
  message: string;
  details?: unknown;
  requestId?: string;
}

// --- Observations (PRD FR-8, FR-16) ------------------------------------------

/** The rules the analysis engine runs today. New kinds are added, never renamed. */
export type ObservationKind = 'price_move' | 'sigma_move' | 'drawdown' | 'allocation_drift';

/** Derived from the size of the statistic, never chosen by a narrator. */
export type ObservationSeverity = 'info' | 'notable' | 'high';

export type ObservationSubjectKind = 'instrument' | 'portfolio';

/**
 * One explained finding.
 *
 * `evidence` is the finding's own numbers, exactly as the rule recorded them,
 * and it is deliberately untyped: each kind records the figures its own
 * sentence might quote, and the set grows whenever a rule does. It is a bag of
 * keys by design, so consumers must read it defensively.
 *
 * Its keys carry their unit as a suffix, which is the only way a reader can
 * know what a number means: `*_minor` is integer minor units of the `currency`
 * (or `base_currency`) recorded alongside it, `*_pct` / `*_ratio` / `*_weight`
 * are fractions where 1 is 100%, and `as_of` / `*_as_of` are ISO 8601 UTC.
 *
 * `explanation` is the sentence shown to the user. Every figure in it comes
 * from `evidence` and is rejected by the evidence validator otherwise
 * (guideline 7), which is what makes the drawer below it a real check rather
 * than decoration.
 */
export interface Observation {
  id: string;
  kind: ObservationKind;
  severity: ObservationSeverity;
  subjectKind: ObservationSubjectKind;
  /** `instrument:NVDA`, `portfolio:allocation:AAPL` — a kind-prefixed handle. */
  subjectRef: string;
  headline: string;
  explanation: string;
  evidence: Record<string, unknown>;
  /** Slugs of the concepts the finding invoked, e.g. `daily-return`. */
  conceptRefs: string[];
  /**
   * Who wrote `explanation`.
   *
   * Both kinds are equally trustworthy about their *figures* - the evidence
   * validator is what guarantees that, and it runs on the model's sentence
   * before it is ever stored. They are not equally informative about anything
   * else, and a reader deciding how much weight to give a sentence is entitled
   * to know which one they are reading.
   *
   * Null on observations written before this was recorded. That is "not
   * recorded", not "template": guessing would attribute authorship nobody
   * checked, and a UI must say the former rather than imply the latter.
   */
  narrationSource: NarrationSource | null;
  /** The template's wording in each translated language (`LocalizedTexts`). */
  localized: LocalizedTexts;
  /**
   * Why the model did not write it, when it did not.
   *
   * Free text rather than a union on purpose. It is diagnostic - a spent
   * budget, a refusing provider, figures the validator would not accept are
   * different problems with different fixes - and an unanticipated value here
   * must never be able to reject an observation that is otherwise fine.
   */
  fallbackReason: string | null;
  createdAt: string;
}

/** `template` is fixed phrasing over checked figures; `llm` is validated prose. */
export type NarrationSource = 'llm' | 'template';

/** Why a finding waited for the digest instead of being pushed. */
export type DigestReason = 'below_floor' | 'quiet_hours' | 'muted' | 'above_floor';

export interface DigestEntry {
  /** Null for a notice that explanations changed, which is not a finding. */
  observationId: string | null;
  headline: string | null;
  /** Empty for a notice, which is written in the interface's own catalogue. */
  localized: LocalizedTexts;
  severity: ObservationSeverity | null;
  subjectRef: string | null;
  reason: DigestReason;
  createdAt: string;
}

/**
 * The daily digest as the web app shows it (FR-13): what the next one will
 * carry, and what the last one delivered. Its findings are all in the feed too;
 * what only this says is which were held back from an interruption, and why.
 */
export interface DigestResponse {
  next: { entries: DigestEntry[] };
  /**
   * Null until a digest has been delivered. `seen`: the user has opened it or
   * dismissed its banner, on any device (UX4, migration 0046).
   */
  last: { sentAt: string; entries: DigestEntry[]; seen: boolean } | null;
}

/**
 * The Insights window (decision 133): seven local days, today first, with each
 * day's findings and unread findings for the main portfolio.
 */
export interface InsightsDaysResponse {
  /** When these were counted; sent back as `upTo` to mark them seen. */
  asOf: string;
  /** Null until the user has opened All findings or Alerts. */
  seenAt: string | null;
  days: { day: string; count: number; unread: number }[];
}

/** Where an alert came from: the main portfolio or an agent's trade (D134). */
export type AlertSource = 'portfolio' | 'agents';

/**
 * A finding the user was told about (decision 134): pushed to Telegram, or held
 * back by quiet hours for the digest. Every agent's, each naming its agent.
 */
export interface Alert extends Omit<Observation, 'kind'> {
  /** Wider than `ObservationKind`: an agent's trade proposal is `agent_trade`. */
  kind: string;
  agent: { id: string; name: string; isPrimary: boolean };
  delivery: {
    /** Quiet hours held it for the digest rather than interrupting. */
    deferred: boolean;
    /** False when the channel was tried and could not deliver - said, never hidden. */
    delivered: boolean;
    sentAt: string | null;
  };
}

export interface AlertsResponse {
  /** Newest first. */
  alerts: Alert[];
  total: number;
  /** The id to pass as `before` for the next page; null when there is none. */
  nextCursor: string | null;
}

export interface ObservationsResponse {
  /** Newest first, and within one scan the most severe first, as returned. */
  observations: Observation[];
  /** How many findings the filter matches in all, so a page can say it is one. */
  total: number;
  /** The id to pass as `before` for the next page; null when there is none. */
  nextCursor: string | null;
}

// --- Per-user settings (migration 0006) --------------------------------------

/**
 * The knobs that decide what reaches the user, and when.
 *
 * Deliberately not the analysis thresholds: those describe how the engine reads
 * a market and belong to whoever operates it, while these describe one person's
 * attention and belong to them. The wire shape is the whole object because
 * `PUT /settings` replaces it whole - see the route for why a patch would let a
 * half-written quiet-hours window exist.
 */
export interface UserSettings {
  /** The floor at which a finding becomes a question to answer, not just news. */
  proposalSeverity: ObservationSeverity;
  /** How long a proposal stays answerable, in hours. */
  proposalTtlHours: number;
  /** The floor for an immediate push. Separate from `proposalSeverity` on purpose. */
  notifySeverity: ObservationSeverity;
  /**
   * A recurring local-time window, `HH:MM`, during which nothing is pushed.
   * Both ends are set or both are null: half a window has no defensible reading.
   * Read in the user's own timezone, and a window that wraps midnight is normal.
   */
  quietHoursStart: string | null;
  quietHoursEnd: string | null;
  /** A one-off silence, ISO 8601 UTC, or null when notifications are live. */
  mutedUntil: string | null;
  /** The language the web interface is shown in (migration 0034). */
  language: UiLanguage;
}

export interface UserSettingsResponse {
  settings: UserSettings;
}

/**
 * A user's own-key spend this month against their safety limit (D209, D250): the
 * Settings card. Integer micro-USD, as `llm_calls` counts it. The month is the
 * user's calendar month in their zone; `resetsOn` is its successor's first day,
 * `YYYY-MM-DD`, a local date.
 */
export interface MonthlySpend {
  /** What this app spent on the user's own OpenRouter key this month, as estimated here. */
  ownKeySpentMicroUsd: number;
  /** The user's monthly safety limit, or null when none is set. */
  safetyLimitMicroUsd: number | null;
  resetsOn: string;
  /**
   * The admin's: with no usable key of their own the installation pays for their
   * calls, so no key is no block (D363). False for everyone else.
   */
  installationFallback: boolean;
}

/** `spend` is null only for a user the server does not know. */
export interface MonthlySpendResponse {
  spend: MonthlySpend | null;
}

/** The period a key's spend ratio counts (D248): its limit's reset, or all time. */
export type KeySpendPeriod = 'day' | 'week' | 'month' | 'total';

/** Days of projected spend left at or below which the indicator warns (D246, D247). */
export const SPEND_WARNING_DAYS = 5;

/** What OpenRouter said the key has spent, against its own limit (D247-D249). */
export interface KeySpendReading {
  /** Spent in `period`: `limit - limit_remaining` with a limit, this UTC month without one (D248). */
  usedMicroUsd: number;
  /** The key's credit limit on OpenRouter; null when it is unlimited. */
  limitMicroUsd: number | null;
  /** Null only for a reset OpenRouter names that this app does not know. */
  period: KeySpendPeriod | null;
  /** When OpenRouter was asked; at most 15 minutes ago (D249). */
  readAt: string;
}

/**
 * The top bar's spend indicator and its Settings details (D247-D250, D281), for a
 * user on their own key. Integer micro-USD, in USD, OpenRouter's currency.
 */
export interface KeySpend {
  key: 'none' | 'valid' | 'failed' | 'unavailable';
  failure: OwnLlmKeyFailure | null;
  /** Null with no working key, or when OpenRouter could not be read. */
  reading: KeySpendReading | null;
  /** The user's own monthly safety limit (D250), with this app's spend against it. */
  safetyLimit: { limitMicroUsd: number; spentMicroUsd: number; resetsOn: string } | null;
  /** Which limit binds first, the one the bar shows; null when neither exists. */
  binding: 'key' | 'safety' | null;
  /** This UTC week's spend on the key per day since Monday (D281); null with none this week. */
  dailyPaceMicroUsd: number | null;
  /** Whole days left at that pace against the binding limit; null with no limit or no pace. */
  daysLeft: number | null;
  /** `daysLeft <= SPEND_WARNING_DAYS`: the bar's warning color and the daily reminder. */
  warning: boolean;
}

/** `GET /settings/llm-usage`: null for the admin, who runs on the installation's key. */
export interface KeySpendResponse {
  spend: KeySpend | null;
}

/** The most a monthly safety limit may be: migration 0068's CHECK, $1,000. */
export const SAFETY_LIMIT_CEILING_MICRO_USD = 1_000_000_000;

/** `PUT /settings/llm-safety-limit`: a limit in micro-USD, or null for none (D250). */
export interface SafetyLimitInput {
  limitMicroUsd: number | null;
}

/**
 * Why a user's model work may not start (D245, D250): no working key of their own,
 * one OpenRouter refused, or their own monthly safety limit spent. A 409's `code`.
 */
export type PayerRefusal = 'own_key_required' | 'own_key_failed' | 'safety_limit_reached';
export const PAYER_REFUSALS = ['own_key_required', 'own_key_failed', 'safety_limit_reached'] as const;

/**
 * Why OpenRouter refused a saved key: 401 `rejected` (D207). A key that is out
 * of credit is not refused as a key: its calls end as `no_credit` and the next
 * one tries again (D438).
 */
export type OwnLlmKeyFailure = 'rejected';

/**
 * Whose key OpenRouter is refusing for lack of credit (D437): the
 * installation's, which only the admin is told about, or the reader's own.
 */
export type CreditOutageKey = 'installation' | 'own_key';

/** Which limit OpenRouter named: the account's balance, the key's limit, or the workspace's budget. */
export const CREDIT_LIMIT_KINDS = ['account', 'key', 'workspace'] as const;
export type CreditLimitKind = (typeof CREDIT_LIMIT_KINDS)[number];

/** One key that is out of credit right now, as `GET /settings/credit-outages` reports it. */
export interface CreditOutage {
  key: CreditOutageKey;
  limit: CreditLimitKind;
  /** When the first call was refused, ISO 8601 UTC. */
  since: string;
}

/**
 * `GET /settings/credit-outages`: every key the signed-in user's work runs on
 * that OpenRouter is refusing for credit now. Empty when none is.
 */
export interface CreditOutagesResponse {
  outages: CreditOutage[];
}

/** Which of a key's two limits leaves less: the account's balance or the key's own limit (D439). */
export type CreditWarningBinding = 'account' | 'key';

/** The warning levels (D440): 1 at under $5 or 5 days left, 2 at under $1 or 1 day. */
export type CreditWarningLevel = 1 | 2;

/**
 * Whose key a warning is about. `both`: the admin's own key and the
 * installation's spend from one OpenRouter account, and its balance binds (D441).
 */
export type CreditWarningKey = CreditOutageKey | 'both';

/** One key whose credit is running low, as `GET /settings/credit-warnings` reports it. */
export interface CreditWarning {
  key: CreditWarningKey;
  level: CreditWarningLevel;
  binding: CreditWarningBinding;
  /** What the latest reading left, in micro-USD. */
  remainingMicroUsd: number;
  /** A decimal string at the latest reading's pace; null when nothing is being spent. */
  daysLeft: string | null;
  /** When the latest reading was taken, ISO 8601 UTC. */
  readAt: string;
}

/**
 * `GET /settings/credit-warnings`: every key the signed-in user's work runs on
 * whose credit is low (D440), the highest open level each. Empty when none is.
 */
export interface CreditWarningsResponse {
  warnings: CreditWarning[];
}

/**
 * A user's own OpenRouter key as the browser may know it (D206): its last four
 * characters and whether it works. The key itself never leaves the AI service.
 */
export interface OwnLlmKey {
  lastFour: string;
  status: 'valid' | 'failed';
  savedAt: string;
  failedAt: string | null;
  failure: OwnLlmKeyFailure | null;
}

/**
 * `GET|PUT|DELETE /settings/llm-key`. `available` is false when the installation
 * cannot use users' keys (no encryption key configured, or not OpenRouter).
 */
export interface OwnLlmKeyResponse {
  available: boolean;
  key: OwnLlmKey | null;
}

export interface SaveOwnLlmKeyRequest {
  apiKey: string;
}

// --- Proposals (migration 0006) ----------------------------------------------

/** The states a proposal can be in. Mirrors the CHECK in migration 0006. */
export type ProposalState = 'pending' | 'approved' | 'rejected' | 'snoozed' | 'expired';

/**
 * What a user can ask for. Deliberately not the same set as the states.
 * `undo` withdraws an approval: back to pending, its ledger row marked revoked.
 */
export type ProposalAction = 'approve' | 'reject' | 'snooze' | 'undo';

/** Where a decision came in. 'system' is the expiry sweep, not a person. */
export type DecisionSurface = 'web' | 'telegram' | 'system';

/**
 * An open question raised from a finding.
 *
 * `state` is **computed**: it accounts for a deadline that has passed and a
 * snooze that has elapsed since the row was last written. `storedState` is what
 * the database holds. They differ for real, and only briefly - between a
 * deadline passing and the sweep noticing - and a client that renders
 * `storedState` would offer a live Approve button on a dead question. Render
 * `state`; `storedState` is here for a debugging session, not for the UI.
 */
export interface Proposal {
  id: string;
  observationId: string;
  /** The action being assented to, in the shape the ledger records it. */
  kind: string;
  payload: unknown;
  state: ProposalState;
  storedState: ProposalState;
  severity: ObservationSeverity;
  subjectRef: string | null;
  headline: string;
  explanation: string | null;
  localized: LocalizedTexts;
  /** The figures behind the headline. Every number in the text appears here. */
  evidence: unknown;
  expiresAt: string;
  snoozedUntil: string | null;
  decidedAt: string | null;
  /** Until when Undo is accepted, for an approval still inside its window. */
  undoableUntil: string | null;
  decidedVia: DecisionSurface | null;
  createdAt: string;
  /** The agent the proposal is for; the real portfolio's is the primary (D1). */
  agentId: string;
  agentName: string;
  agentIsPrimary: boolean;
  /** An `assistant` proposal: whether its conversation still exists (D393); null for other kinds. */
  assistantConversationExists: boolean | null;
  /** The scan that proposed a trade (migration 0044); null for every other kind. */
  scanId: string | null;
  /** What that scan looked at before proposing, read from its transcript; null without a scan. */
  evidenceChecked: EvidenceChecked | null;
  /**
   * A trade raised while its market was closed: when the market opens (D398).
   * Until then the proposal is approved for the open rather than now. Null when
   * it was raised while the market was open, and for every other kind.
   */
  opensAt: string | null;
  /** The approval for the open, when the user gave one (D398-D400); null otherwise. */
  openApproval: OpenApproval | null;
}

/**
 * What became of an approval for the open (migration 0087): `queued` until the
 * open, then filled, refused (with the refusal's code), cancelled by the user,
 * expired while still waiting, or superseded by a newer proposal for the same
 * agent and symbol (D400).
 */
export const OPEN_APPROVAL_STATES = ['queued', 'filled', 'refused', 'cancelled', 'expired', 'superseded'] as const;
export type OpenApprovalState = (typeof OPEN_APPROVAL_STATES)[number];

export interface OpenApproval {
  state: OpenApprovalState;
  surface: 'web' | 'telegram';
  /** When the user approved it for the open. */
  at: string;
  /** A refusal's code (`price_far_from_agent`, `insufficient_cash`, ...); null unless refused. */
  reason: string | null;
}

/** `POST /proposals/:id/open-approval`: queued now, or already queued; and when it fills. */
export interface OpenApprovalResult {
  outcome: 'queued' | 'unchanged';
  opensAt: string;
}

/**
 * The read-only tools an agent's scan may call (`services/ai/app/agents/tools.py`).
 * A name the scan called that is not here is counted, never shown raw: every
 * surface renders a tool through its catalogue.
 */
export const SCAN_TOOLS = [
  'search_universe',
  'get_quote',
  'get_price_history',
  'get_findings',
  'get_news',
  'get_position',
  'explain_concept',
  'get_fundamentals',
] as const;
export type ScanToolName = (typeof SCAN_TOOLS)[number];

export function isScanToolName(name: string): name is ScanToolName {
  return (SCAN_TOOLS as readonly string[]).includes(name);
}

/** One thing a scan checked: a tool, what it asked about, and how far back. */
export interface ToolCheck {
  tool: ScanToolName;
  /** A symbol, a list of them, or a search phrase, as the scan passed it; null when it passed none. */
  subject: string | null;
  /** The window it asked for: trading days for price history, calendar days for news; null when unstated. */
  days: number | null;
}

/** The "Evidence checked" line under a trade proposal, derived from its scan's transcript. */
export interface EvidenceChecked {
  /** In the order the scan first made each check; a repeated check is one entry. */
  checks: ToolCheck[];
  /** Calls to a tool not in `SCAN_TOOLS`: counted, so the line never claims less than happened. */
  otherCalls: number;
}

/** The proposal kinds an agent's scan writes (migration 0044, D26). */
export const TRADE_PROPOSAL_KINDS = ['buy', 'sell'] as const;
export type TradeProposalKind = (typeof TRADE_PROPOSAL_KINDS)[number];

export function isTradeProposalKind(kind: string): kind is TradeProposalKind {
  return (TRADE_PROPOSAL_KINDS as readonly string[]).includes(kind);
}

/** A trade proposal's `payload`: what the agent proposed, at the price it saw (D47). */
export interface TradeProposalPayload {
  symbol: string;
  /** Whole shares as a decimal string (guideline 4, D9). */
  quantity: string;
  /** The agent's price: the quote when its scan answered. */
  priceMinor: number;
  priceAsOf: string | null;
  currency: 'USD';
  /** Sells from the same scan whose proceeds this buy needs: approve those first (D197). */
  fundedBy?: string[];
}

/** *Approve* on a trade proposal: the trade at the live price, beside the agent's (D47). */
export interface TradeApprovalPreview {
  proposalId: string;
  agentPriceMinor: number;
  /** Signed distance of the live price from the agent's, in basis points. */
  distanceBps: number;
  /** The most the live price may be from the agent's for a preview at all. */
  maxDistanceBps: number;
  trade: TradePreview;
  /** The agent's limits this buy would break (D299, D301): a warning, never a refusal. */
  mandateBreaches: MandateBreach[];
}

/**
 * A rule of the agent's mandate an approval would break: a size rule (D299), with
 * how far and the setting that would allow it, or a universe rule (D301). Capital
 * is cash plus holdings at cost before the trade (D171). A size suggestion is a
 * whole percent, or null when no allowed value would do.
 */
export type MandateBreach =
  | {
      rule: 'max_position';
      limitBps: number;
      capitalMinor: number;
      /** The position at cost after the buy, and its share of capital, rounded up. */
      positionAfterMinor: number;
      positionAfterBps: number;
      /** How far past the limit, rounded up to the cent. */
      overByMinor: number;
      suggestedBps: number | null;
    }
  | {
      rule: 'cash_buffer';
      limitBps: number;
      capitalMinor: number;
      /** Cash after the buy and its fee, and its share of capital, rounded down. */
      cashAfterMinor: number;
      cashAfterBps: number;
      /** How far under the minimum, rounded up to the cent. */
      shortByMinor: number;
      suggestedBps: number;
    }
  | {
      rule: 'max_holdings';
      limit: number;
      heldCount: number;
      suggestedLimit: number | null;
    }
  /** The universe rules (D301): the symbol was blocked, or the universe narrowed, after the scan proposed it. */
  | { rule: 'blocked' }
  | { rule: 'etf' }
  | {
      rule: 'market_cap';
      band: MarketCap;
      allowed: MarketCap[];
    }
  | {
      rule: 'selection';
      assetClass: 'equity' | 'etf';
      sector: string | null;
      industry: string | null;
      category: string | null;
      /**
       * The narrowest name that would allow it - the instrument's industry, or an
       * ETF's category - when the taxonomy lists it; null when none can be chosen.
       */
      suggested: { field: 'industries' | 'etfCategories'; name: string } | null;
    }
  /** The rule could not be decided: no instrument row, or an equity with no USD market cap. */
  | { rule: 'unchecked'; missing: 'profile' | 'market_cap' };

/** *Confirm*: the fill, written in the approval's transaction. */
export interface TradeApprovalResult {
  state: ProposalState;
  fill: FillView;
  cashMinor: number;
  heldQuantity: string;
}

/** A refused approval (D49): the proposal stayed pending, and this is its record. */
export interface ProposalAttempt {
  surface: 'web' | 'telegram';
  /** The refusal's code, e.g. `price_far_from_agent`, `market_closed`, `insufficient_cash`. */
  reason: string;
  agentPriceMinor: number;
  livePriceMinor: number | null;
  quoteAsOf: string | null;
  at: string;
}

export interface ProposalsResponse {
  proposals: Proposal[];
}

/** One immutable entry in a proposal's audit trail. */
export interface ProposalTransition {
  from: ProposalState;
  to: ProposalState;
  surface: DecisionSurface;
  /** False when the clock did this rather than a person. */
  byUser: boolean;
  at: string;
}

export interface ProposalDetailResponse {
  proposal: Proposal;
  /** Newest first. Explains a state the user never set themselves. */
  transitions: ProposalTransition[];
  /** Refused approvals of a trade proposal, newest first (D49). */
  attempts: ProposalAttempt[];
  /** A trade proposal's re-check (D212); null for every other kind. */
  recheck: ProposalRecheck | null;
}

// --- Re-checking a trade proposal (D212-D217, D431-D433) -----------------------

/**
 * Why a trade proposal is (or was) re-checked: it expired unanswered (D212), or
 * the user approved it and the approval was refused because the live price is
 * too far from the agent's (`price_far_from_agent`, D431). A re-check of a moved
 * price closes the proposal either way (D432): replaced by the new proposal, or
 * withdrawn with the agent's reason.
 */
export const RECHECK_CAUSES = ['expired', 'price_moved'] as const;
export type RecheckCause = (typeof RECHECK_CAUSES)[number];

/** How long after its expiry a trade proposal may be re-checked (D215). The AI service's `RECHECK_WINDOW`. */
export const RECHECK_WINDOW_DAYS = 7;

/**
 * Why a re-check's trade was refused, by the server's check (D214): the AI
 * service's `RefusalCode`, plus `no_answer` for a re-check whose model gave
 * none the server could read. Each is a sentence in the catalogues.
 */
export const RECHECK_CHECKS = [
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
  'no_answer',
] as const;
export type RecheckCheck = (typeof RECHECK_CHECKS)[number];

/** A re-check that reached no answer, and so did not use the refresh up (D213). */
export const RECHECK_UNANSWERED = [
  'failed',
  'budget_reached',
  'cap_reached',
  'own_key_failed',
  'own_key_required',
  'no_credit',
  'provider_refused',
] as const;
export type RecheckUnanswered = (typeof RECHECK_UNANSWERED)[number];

/** Why a re-check proposed nothing: the agent's own reason, or the check that refused it (D214). */
export type RecheckDeclined = { kind: 'agent'; thesis: string } | { kind: 'check'; check: RecheckCheck };

/** What one re-check came to. `at` is when it started. */
export type RecheckResult =
  | { outcome: 'proposed'; scanId: string; at: string; proposalId: string }
  | { outcome: 'declined'; scanId: string; at: string; reason: RecheckDeclined }
  | { outcome: 'unanswered'; scanId: string; at: string; cause: RecheckUnanswered }
  | { outcome: 'running'; scanId: string; at: string };

export interface ProposalRecheck {
  /**
   * Whether *Re-check* is offered now (D215, D431): expired unanswered within the
   * window, or pending with an approval refused for a moved price; not used up.
   */
  available: boolean;
  /** Why it is offered, or why the last one ran; null when neither applies. */
  cause: RecheckCause | null;
  /** The latest re-check, if there was one. */
  last: RecheckResult | null;
  /** The later approved proposal that already made this trade (D218); null when none did. */
  supersededBy: string | null;
}

/**
 * The answer to a decision.
 *
 * `unchanged` is a success, not an error: it means the proposal was already in
 * the state asked for, which is what a second tap on the same button produces -
 * usually because the first reply was lost, and that user did nothing wrong.
 */
export interface DecisionResponse {
  outcome: 'applied' | 'unchanged';
  state: ProposalState;
  /** The ledger row an approval wrote. Null for every other outcome. */
  intentId: string | null;
}

// --- Target weights (migration 0001; `PUT /targets`) --------------------------

/**
 * One instrument's intended share of the portfolio.
 *
 * `weight` is a decimal string in the same units the database holds -
 * `numeric(6, 4)`, so `'0.2500'` is a quarter of the portfolio - and it stays a
 * string for the same reason a quantity does: a float on the wire would round
 * the number the user typed, and this is a number they will later compare
 * against the drift reported back to them.
 *
 * A weight of `'0.0000'` is a real target and not the absence of one. "I mean to
 * hold none of this" produces drift equal to whatever is still held; no target
 * at all produces no finding ever. Nothing in this contract may collapse the
 * two.
 */
export interface TargetWeight {
  symbol: string;
  /** The instrument's name, when one is known. Present on reads only. */
  name: string | null;
  weight: string;
}

export interface TargetsResponse {
  targets: TargetWeight[];
}

/** The whole set, written at once: `PUT /targets` replaces rather than merges. */
export interface TargetsUpdateRequest {
  targets: { symbol: string; weight: string }[];
}

export interface TargetsUpdateResponse {
  targets: { symbol: string; weight: string }[];
  /** Rows stored. Lower than `targets.length` only if a symbol was dropped. */
  count: number;
  /**
   * What the set adds up to, as a decimal string. Reported, never assumed: a
   * set may legitimately cover three of eight holdings, and no weight is
   * renormalised against this.
   */
  sum: string;
}

// --- Narration health (M4 debt; GET /narration) -------------------------------

/**
 * Whether explanations are being written by a model, and if not, why not.
 *
 * The states are distinct because their remedies are. A spent budget is fixed
 * by paying, a refusing provider by waiting or leaving a shared pool, and
 * sentences the evidence validator refuses only by a more capable model - no
 * amount of waiting or paying for the same one will help. A single "degraded"
 * would send a reader to the wrong answer, and "exhausted" would be wrong
 * outright for a model that answers every request and still narrates nothing.
 *
 * No model and no "free" or "paid" tier: those were read from `LLM_MODEL`,
 * which is not the model a user's explanations run on (D244, D353).
 */
export type NarrationState =
  /** No provider was asked for. A configuration, not a failure. */
  | 'off'
  /** The model is writing the explanations. */
  | 'narrating'
  /** The provider refused: a busy shared pool, or an outage. */
  | 'unavailable'
  /** The spend ceiling stopped the calls. */
  | 'exhausted'
  /** The model answers and the evidence validator refuses its figures. */
  | 'rejected'
  /** Nothing recorded yet, or the AI service could not be reached. */
  | 'unknown'
  /** The user has no working OpenRouter key of their own, so templates explain (D245). */
  | 'own_key';

export interface NarrationHealthResponse {
  state: NarrationState;
  /** Explanations the state was read from. Zero means nothing is claimed. */
  sampleSize: number;
  /** The raw reason, for an operator rather than a reader. */
  lastFallbackReason: string | null;
}

// --- Concept corpus (M3; GET /concepts/:slug) ---------------------------------

/**
 * One `##` section of a concept explainer, as the ingester chunked it.
 *
 * `id` is the stored chunk id and is stable across re-ingestion of an unchanged
 * document, which is what makes it citable. `ord` is its position, so the
 * sections render in the order they were written rather than in whatever order
 * a query returned them.
 */
export interface ConceptSection {
  id: string;
  ord: number;
  heading: string | null;
  text: string;
}

/**
 * A concept explainer, whole.
 *
 * Delivered entire rather than as a ranked retrieval result: a chip names one
 * concept exactly, so there is nothing to score. `license` and `source` travel
 * with it because the corpus is required to be licence-clean, and a reader is
 * entitled to know who wrote the explanation they are being shown.
 */
export interface ConceptDocument {
  slug: string;
  title: string;
  source: string;
  uri: string | null;
  license: string;
  sections: ConceptSection[];
}

// --- Telegram binding (M4; GET /telegram/binding) -----------------------------

export interface TelegramBindingResponse {
  connected: boolean;
  /** Display only. A username is changeable by its owner, so nothing authorises off it. */
  username: string | null;
  boundAt: string | null;
}

/**
 * A freshly minted connect link.
 *
 * The URL is a bearer credential for one act: whoever opens it in Telegram
 * binds *their* chat to this account. It is single-use and short-lived, and it
 * is never to be shared - which the UI has to say out loud, because a `t.me`
 * link looks like an ordinary link.
 */
export interface TelegramConnectLink {
  url: string;
  expiresAt: string;
}

// --- News (articles linked to instruments) ----------------------------------

/**
 * An article linked to an instrument. `instruments` carries the rule that linked
 * it and the exact text that matched, because a link is evidence and evidence
 * without its provenance cannot be checked.
 */
export interface NewsArticle {
  id: string;
  url: string;
  source: string;
  title: string;
  /** Null when the publisher gave none. Never invented. */
  publishedAt: string | null;
  fetchedAt: string;
  instruments: { symbol: string; matchMethod: string; matchedText: string | null; salience: string }[];
  /** The lexicon model's opinion, -1..1 as a decimal string; null when unscored. */
  sentiment: { score: string; magnitude: string; model: string } | null;
}

export interface NewsCollectionState {
  lastRunAt: string;
  status: 'ok' | 'degraded' | 'failed' | 'skipped';
  /** Providers that refused or errored in that run, by name ("gdelt"). */
  failedProviders: string[];
}

/* -- the assistant (`/ask` with tools, migration 0052) ----------------------- */

/** How a reply ended. Every one is a 200 and is shown as itself. */
export type AssistantOutcome =
  | 'answer'
  | 'decline'
  | 'clarify'
  | 'failed'
  | 'budget_reached'
  | 'cap_reached'
  | 'no_model'
  | 'own_key_failed'
  | 'own_key_required'
  | 'no_credit';
export type AssistantDeclineReason = 'off_domain' | 'advice' | 'action' | 'prompt';

/** Where a fact in a reply came from, built by the server from the tools that ran. */
export interface AssistantSourceView {
  kind: 'news' | 'concept' | 'page' | 'data';
  label: string;
  /** An outside page, such as a news article. */
  url: string | null;
  /** A page of this app, such as `/insights`. */
  link: string | null;
  published: string | null;
}

/** What became of a proposal the assistant drafted (D393). `expired` is computed from its age. */
export type AssistantDraftState = 'open' | 'added' | 'closed' | 'expired';

/** A proposal the assistant drafted, as a reply shows it: nothing is written until the user taps. */
export interface AssistantProposalDraftView {
  action: ActionableRating;
  symbol: string;
  /** In the language of the question; its figures were checked. */
  reason: string;
  state: AssistantDraftState;
  expiresAt: string;
  /** The proposal in the inbox, once added. */
  proposalId: string | null;
  /** The tap found the same word already open on this stock, so it wrote nothing new. */
  alreadyOpen: boolean;
}

/** `POST /assistant/messages`. */
export interface AssistantMessageInput {
  message: string;
  /** Omitted to start a new conversation. */
  conversationId?: string;
}

/** The reply to `POST /assistant/messages`. */
export interface AssistantReplyView {
  /** Null only for a blank question, which starts nothing. */
  conversationId: string | null;
  messageId: string | null;
  outcome: AssistantOutcome;
  reason: AssistantDeclineReason | null;
  /** Markdown; every figure in it was checked against what the tools returned. */
  text: string;
  sources: AssistantSourceView[];
  suggestions: string[];
  /**
   * The model the user chose for Ask, when this answer ran on a fallback because
   * OpenRouter no longer lists it (D284); null otherwise. A model id: data, not copy.
   */
  fallbackFrom: string | null;
  /** Only when the user explicitly asked for a proposal (D393). */
  proposalDraft: AssistantProposalDraftView | null;
}

export interface AssistantConversationSummary {
  id: string;
  title: string;
  createdAt: string;
  updatedAt: string;
}

/** `GET /assistant/conversations`, newest first. */
export interface AssistantConversationsResponse {
  conversations: AssistantConversationSummary[];
}

export interface AssistantMessageView {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  /** Null for the user's own messages. */
  outcome: AssistantOutcome | null;
  reason: AssistantDeclineReason | null;
  sources: AssistantSourceView[];
  suggestions: string[];
  createdAt: string;
  proposalDraft: AssistantProposalDraftView | null;
}

/** `GET /assistant/conversations/:id`. */
export interface AssistantConversationResponse {
  conversation: AssistantConversationSummary;
  messages: AssistantMessageView[];
}
