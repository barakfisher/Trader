/**
 * Per-user settings: what reaches this user, and when.
 *
 * These are the user's knobs, not the operator's. The analysis thresholds stay
 * in the AI service's configuration because they describe how the engine reads
 * a market; what crosses from a finding into a question, and what is allowed to
 * interrupt someone's evening, is a statement about one person's attention and
 * has to be theirs to make. Migration 0006 argues the split at length.
 *
 * `PUT` replaces the whole object, like `PUT /targets`. A patch would let one
 * request set `quietHoursStart` and leave `quietHoursEnd` behind, and a half-set
 * window is exactly what the database refuses - so a patch API would spend its
 * life explaining a constraint violation that a whole-object write cannot cause.
 *
 * The database CHECKs are restated here rather than left to fire. A constraint
 * violation reaches the client as a 500 with a Postgres string in it, which
 * tells the user nothing they can act on; restating the rule turns each one into
 * a named error with the offending value attached. The duplication is deliberate
 * and bounded: the database remains the authority, because it is the only place
 * that can refuse a bad write from every writer at once.
 */

import type { Context, Hono } from 'hono';
import { z } from 'zod';

import {
  UI_LANGUAGES,
  type CreditOutagesResponse,
  type CreditWarningsResponse,
  type MonthlySpendResponse,
  type ObservationSeverity,
  type KeySpendResponse,
  type OwnLlmKeyResponse,
  SAFETY_LIMIT_CEILING_MICRO_USD,
  type SafetyLimitInput,
  type ModelChoicesResponse,
  type UiLanguage,
  USER_LLM_SCOPES,
  type UserLlmScope,
  type UserSettings,
} from '@traders/shared';

import {
  getMonthlySpend,
  listOpenCreditOutages,
  listOpenCreditWarnings,
  getOrCreateUserSettings,
  replaceUserSettings,
  setSafetyLimit,
  setUserModel,
  type UserSettingsRow,
} from '../../db/queries.js';
import { toCreditWarnings } from '../../services/creditWarnings.js';
import { AiServiceError, type OwnLlmKeyState } from '@traders/shared/ai';

import { keySpendOf } from '../../services/keySpend.js';
import { modelChoiceRefusal, modelChoiceSchema, readModelChoices, relayModels } from '../../services/modelChoices.js';
import { currentUserId, type AppEnv } from '../app.js';
import { ApiProblem, badRequest, notFound, unprocessable, upstreamFailure } from '../errors.js';

/**
 * The severity ladder, ascending, mirroring the CHECK on both severity columns
 * in migration 0006. A runtime list rather than the `ObservationSeverity` type
 * alone, because zod has to reject an unknown level before the database does.
 */
const SEVERITY_LEVELS = ['info', 'notable', 'high'] as const;

/**
 * The proposal TTL bounds, restating `proposal_ttl_hours BETWEEN 1 AND 168`.
 * One hour is the shortest window in which a person can plausibly answer; a week
 * is the point past which the prices a proposal was raised against no longer
 * describe the same decision, which is the reason proposals expire at all.
 */
const MIN_PROPOSAL_TTL_HOURS = 1;
const MAX_PROPOSAL_TTL_HOURS = 168;

/**
 * A 24-hour wall clock, which is what a `time` column accepts. Seconds are not
 * offered: quiet hours are a human boundary, and a window that ends at 07:00:30
 * claims a precision nobody chose.
 */
const TIME_OF_DAY_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/;

const timeOfDay = z
  .string()
  .regex(TIME_OF_DAY_PATTERN, 'a quiet-hours boundary must be a 24-hour HH:MM time')
  .nullable();

const putSchema = z.object({
  proposalSeverity: z.enum(SEVERITY_LEVELS),
  // An integer, not a duration string: hours are what the column stores, and a
  // fractional hour would be rounded by the database rather than by the user.
  proposalTtlHours: z.number().int(),
  notifySeverity: z.enum(SEVERITY_LEVELS),
  quietHoursStart: timeOfDay,
  quietHoursEnd: timeOfDay,
  // ISO 8601 UTC with an offset, like every other timestamp on this wire. Null
  // clears the mute, which is the only way to end one early.
  mutedUntil: z.string().datetime({ offset: true }).nullable(),
  // Required, like every field: this is a replace, and a language left out
  // would otherwise be reset to English by the user's next unrelated save.
  language: z.enum(UI_LANGUAGES),
});

/**
 * The stored row as the client sees it.
 *
 * The severities are cast rather than re-validated: the column's CHECK is the
 * guarantee, and a defensive re-parse here would only be able to report that the
 * database contains something the database says it cannot contain.
 */
function toWire(row: UserSettingsRow): UserSettings {
  return {
    proposalSeverity: row.proposal_severity as ObservationSeverity,
    proposalTtlHours: row.proposal_ttl_hours,
    notifySeverity: row.notify_severity as ObservationSeverity,
    quietHoursStart: row.quiet_hours_start,
    quietHoursEnd: row.quiet_hours_end,
    mutedUntil: row.muted_until?.toISOString() ?? null,
    language: row.language as UiLanguage,
  };
}

const saveKeySchema = z.object({ apiKey: z.string().min(1).max(1000) }).strict();

/** Migration 0068's CHECK, restated so a wrong value is a named 400, not a 500. */
const safetyLimitSchema = z
  .object({ limitMicroUsd: z.number().int().min(1).max(SAFETY_LIMIT_CEILING_MICRO_USD).nullable() })
  .strict() satisfies z.ZodType<SafetyLimitInput>;

/** The AI service's refusals of a save, said to the browser under the same codes. */
const OWN_KEY_REFUSALS: Record<string, { status: 422 | 502 | 503; message: string }> = {
  key_malformed: { status: 422, message: 'that is not an API key' },
  key_rejected: { status: 422, message: 'OpenRouter refused this key' },
  key_check_unreachable: { status: 502, message: 'OpenRouter could not be asked about this key' },
  own_keys_unavailable: { status: 503, message: "this installation does not use users' own keys" },
};

async function relayOwnKey(call: () => Promise<OwnLlmKeyState>): Promise<OwnLlmKeyState> {
  try {
    return await call();
  } catch (error) {
    if (!(error instanceof AiServiceError)) throw error;
    const code = (error.body as { detail?: { code?: string } } | undefined)?.detail?.code;
    const refusal = code === undefined ? undefined : OWN_KEY_REFUSALS[code];
    if (refusal) throw new ApiProblem(refusal.status, code!, refusal.message);
    throw upstreamFailure(error.status, 'Your API key could not be reached.');
  }
}

function toOwnKeyResponse(state: OwnLlmKeyState): OwnLlmKeyResponse {
  return {
    available: state.available,
    key: state.key && {
      lastFour: state.key.last_four,
      status: state.key.status,
      savedAt: state.key.saved_at,
      failedAt: state.key.failed_at,
      failure: state.key.failure,
    },
  };
}

export function registerSettingsRoutes(app: Hono<AppEnv>): void {
  app.get('/settings', async (context) => {
    // Materialising on read means a user who has never opened this page is not a
    // special case anywhere else: every reader sees a row, and the defaults it
    // holds are the schema's, stated once for both services.
    const row = await getOrCreateUserSettings(currentUserId(context));
    return context.json({ settings: toWire(row) });
  });

  // Own-key spend and the safety limit (D209, D250), the admin's too (D363).
  app.get('/settings/llm-spend', async (context) => {
    const row = await getMonthlySpend(currentUserId(context));
    const body: MonthlySpendResponse = {
      spend: row && {
        ownKeySpentMicroUsd: Number(row.own_key_spent_micro_usd),
        safetyLimitMicroUsd: row.safety_limit_micro_usd === null ? null : Number(row.safety_limit_micro_usd),
        resetsOn: row.resets_on,
        installationFallback: row.installation_fallback,
      },
    };
    return context.json(body);
  });

  // The keys this user's work runs on that OpenRouter is refusing for credit now
  // (D437): their own, and for the admin the installation's too. The banner on
  // every screen reads this; nothing here is about anybody else's key.
  app.get('/settings/credit-outages', async (context) => {
    const rows = await listOpenCreditOutages(currentUserId(context));
    const body: CreditOutagesResponse = {
      outages: rows.map((row) => ({
        key: row.key_owner === null ? 'installation' : 'own_key',
        limit: row.limit_kind,
        since: row.started_at.toISOString(),
      })),
    };
    return context.json(body);
  });

  // The keys this user's work runs on whose credit is running low (D440, D441):
  // the banner's warning ahead, before any call is refused. Same audience as
  // the outages above: their own key, and for the admin the installation's.
  app.get('/settings/credit-warnings', async (context) => {
    const body: CreditWarningsResponse = {
      warnings: toCreditWarnings(await listOpenCreditWarnings(currentUserId(context))),
    };
    return context.json(body);
  });

  // The top bar's spend indicator (D247-D250, D281): OpenRouter's reading of the
  // user's own key, cached 15 minutes per user by the AI service (D249), against
  // whichever limit binds first. Null for the admin with no key of their own:
  // the installation pays for those calls, so there is no key to read (D363).
  app.get('/settings/llm-usage', async (context) => {
    const userId = currentUserId(context);
    let state;
    try {
      state = await context.get('ai').ownLlmKeyUsage(userId, context.get('requestId'));
    } catch (error) {
      if (!(error instanceof AiServiceError)) throw error;
      throw upstreamFailure(error.status, 'Your key could not be read.');
    }
    if (context.get('user')?.role === 'admin' && (!state.available || state.key === null)) {
      const body: KeySpendResponse = { spend: null };
      return context.json(body);
    }
    const body: KeySpendResponse = { spend: keySpendOf(state, await getMonthlySpend(userId), new Date()) };
    return context.json(body);
  });

  // The user's own monthly brake on what this app spends on their key (D250),
  // the admin's personal key's too (D363); the installation's own key is under
  // its daily guard instead.
  app.put('/settings/llm-safety-limit', async (context) => {
    const userId = currentUserId(context);
    const parsed = safetyLimitSchema.safeParse(await context.req.json().catch(() => null));
    if (!parsed.success) {
      throw badRequest(
        'invalid_body',
        `expected { limitMicroUsd: 1-${SAFETY_LIMIT_CEILING_MICRO_USD} or null }`,
        parsed.error.issues,
      );
    }
    const limit = await setSafetyLimit(userId, parsed.data.limitMicroUsd);
    const body: SafetyLimitInput = { limitMicroUsd: limit };
    return context.json(body);
  });

  // A user's own OpenRouter key (D206). Relayed to the AI service, which alone
  // holds the encryption key; the key arrives once, in the PUT's body, and no
  // answer carries more than its last four characters. The admin may save one
  // too: it pays for the admin's own calls, apart from the installation (D363).
  app.get('/settings/llm-key', async (context) => {
    const userId = currentUserId(context);
    return context.json(toOwnKeyResponse(await relayOwnKey(() => context.get('ai').ownLlmKey(userId, context.get('requestId')))));
  });

  app.put('/settings/llm-key', async (context) => {
    const userId = currentUserId(context);
    const parsed = saveKeySchema.safeParse(await context.req.json().catch(() => null));
    // No issues attached: zod's would quote the value, and the value is a key.
    if (!parsed.success) throw badRequest('invalid_body', 'expected { apiKey: string }');
    const state = await relayOwnKey(() =>
      context.get('ai').saveOwnLlmKey(userId, parsed.data.apiKey, context.get('requestId')),
    );
    return context.json(toOwnKeyResponse(state));
  });

  app.delete('/settings/llm-key', async (context) => {
    const userId = currentUserId(context);
    return context.json(
      toOwnKeyResponse(await relayOwnKey(() => context.get('ai').removeOwnLlmKey(userId, context.get('requestId')))),
    );
  });

  // A user's own model for Ask and for explanations, from OpenRouter's list
  // (D244, D283); each agent's is under `/agents/:id/model`. The admin chooses
  // here like every user (D360): their calls differ only in who pays.
  app.get('/settings/llm-models', async (context) => {
    const body: ModelChoicesResponse = await relayModels(() =>
      readModelChoices(context.get('ai'), currentUserId(context), context.get('requestId')),
    );
    return context.json(body);
  });

  app.put('/settings/llm-models/:scope', async (context) => {
    const userId = currentUserId(context);
    const scope = context.req.param('scope');
    if (!(USER_LLM_SCOPES as readonly string[]).includes(scope)) {
      // An unknown scope is no resource of this user's, like an unknown id.
      throw notFound(`no such model scope; the scopes are ${USER_LLM_SCOPES.join(', ')}`);
    }
    const parsed = modelChoiceSchema.safeParse(await context.req.json().catch(() => null));
    if (!parsed.success) throw badRequest('invalid_body', 'expected { model: string | null }', parsed.error.issues);
    const ai = context.get('ai');
    const refusal = modelChoiceRefusal(await relayModels(() => ai.llmListed(context.get('requestId'))), parsed.data.model);
    if (refusal !== null) throw refusal;
    await setUserModel(userId, scope as UserLlmScope, parsed.data.model);
    const body: ModelChoicesResponse = await relayModels(() => readModelChoices(ai, userId, context.get('requestId')));
    return context.json(body);
  });

  app.put('/settings', async (context) => {
    const parsed = putSchema.safeParse(await context.req.json().catch(() => null));
    if (!parsed.success) {
      throw badRequest('invalid_body', 'settings payload failed validation', parsed.error.issues);
    }
    const settings = parsed.data;

    if (
      settings.proposalTtlHours < MIN_PROPOSAL_TTL_HOURS ||
      settings.proposalTtlHours > MAX_PROPOSAL_TTL_HOURS
    ) {
      throw unprocessable(
        'proposal_ttl_out_of_range',
        `a proposal must stay answerable for between ${MIN_PROPOSAL_TTL_HOURS} and ${MAX_PROPOSAL_TTL_HOURS} hours`,
        { min: MIN_PROPOSAL_TTL_HOURS, max: MAX_PROPOSAL_TTL_HOURS, given: settings.proposalTtlHours },
      );
    }

    /**
     * The pair rule, restating `user_settings_quiet_hours_are_a_pair`. A window
     * with one end set is not a narrower window, it is an unanswerable question:
     * nothing can decide when it stops. Saying so here means the user is told
     * which end they left empty instead of being handed a constraint name.
     */
    if ((settings.quietHoursStart === null) !== (settings.quietHoursEnd === null)) {
      throw unprocessable(
        'quiet_hours_must_be_a_pair',
        'quiet hours need both a start and an end, or neither',
        { quietHoursStart: settings.quietHoursStart, quietHoursEnd: settings.quietHoursEnd },
      );
    }

    /**
     * A window whose two ends are the same minute has no reading either: it is
     * zero long or a whole day, and nothing in the schema or in the sweep that
     * will read it decides which. Migration 0006 could have refused it and did
     * not; a settled migration is not worth reopening for a case no writer
     * produces on purpose, so it is refused at the only writer there is - and
     * written down here, because the next reader of the column would otherwise
     * have to pick an answer.
     */
    if (settings.quietHoursStart !== null && settings.quietHoursStart === settings.quietHoursEnd) {
      throw unprocessable(
        'quiet_hours_window_is_empty',
        'quiet hours must start and end at different times',
        { quietHoursStart: settings.quietHoursStart },
      );
    }

    /**
     * A mute that has already ended is not a mute, and storing one would leave
     * the page showing a silence that is not in force. The database has no CHECK
     * for this - it cannot, since `now()` moves - so it is refused here, in the
     * same spirit as the snooze-in-the-past refusal in the state machine. An
     * equal timestamp is in the past by the time it is stored, hence `<=`.
     */
    if (settings.mutedUntil !== null && new Date(settings.mutedUntil) <= new Date()) {
      throw unprocessable('muted_until_in_the_past', 'a mute must end in the future', {
        mutedUntil: settings.mutedUntil,
      });
    }

    const stored = await replaceUserSettings(currentUserId(context), settings);
    // The stored row, not the request echoed back: the client re-renders from
    // what was written, so a value the database normalised is never displayed in
    // the form the user happened to type it in.
    return context.json({ settings: toWire(stored) });
  });
}

export { MAX_PROPOSAL_TTL_HOURS, MIN_PROPOSAL_TTL_HOURS, SEVERITY_LEVELS };
