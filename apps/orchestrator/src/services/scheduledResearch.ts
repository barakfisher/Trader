/**
 * The daily research on the main portfolio (D254, D290).
 *
 * **When:** once a New York trading day, in the window after the close - the
 * same `post_close` slot an agent's scans may take, from fifteen minutes after
 * the close to midnight New York (`scanSchedule.ts`). Research reads the day's
 * closes and news, so after the close is when there is a day to read.
 *
 * **How it is triggered:** inside the 15-minute `agent_scans` ask
 * (`scheduledScans.ts`), as another kind of attempt on the same queue - not a
 * run kind of its own with its own CronJob. The plan already reads the
 * calendar, the active users and the attempts in Postgres, and retries a
 * failure an hour later inside the window (D69); research needs exactly that.
 * Each attempt is a `runs` row of kind `research` (0070) keyed
 * `research:<agent>:<day>:<n>`, so a repeated ask or a restart never starts a
 * day's research twice. Nothing runs unless the installation schedules (D71).
 *
 * **What an attempt does:** asks the AI service to start the run, which
 * answers at once (202) and rates the holdings in the background. The attempt's
 * outcome is whether the run started; the ratings' are the run's own row. How
 * the run ended reaches the attempt's row later (`settleScheduledResearch`, D445).
 */

import {
  PAYER_REFUSALS,
  RESEARCH_REFUSALS,
  RESEARCH_STOPS,
  RESEARCH_STOPS_TOLD,
  UI_LANGUAGES,
  type LocalizedTexts,
} from '@traders/shared';
import { AiServiceError, type AiClient } from '@traders/shared/ai';

import {
  claimRun,
  finishRun,
  getOrCreateUserSettings,
  getUser,
  listResearchAttemptsToSettle,
  listSlotAttempts,
  settleResearchAttempt,
  type ResearchAssignmentRow,
  type ResearchAttemptToSettleRow,
} from '../db/queries.js';
import { accountHold } from './accountHold.js';
import { logger } from '../logger.js';
import { messagesFor, type NoticeText } from '../notify/messages.js';
import type { Notifier } from '../notify/notifier.js';
import { fanOut, settingsForNotification } from './notifications.js';
import { dueSlots, type DueSlot, type Session } from './scanSchedule.js';
import type { SlotAttemptJob } from './scheduledScans.js';

/** The research's one slot a day: after the close (D290). */
export const RESEARCH_SCHEDULE = { everyHours: null, preOpen: false, postClose: true } as const;

/** One day's research identity: the prefix of each attempt's run key. */
export function researchSlotKey(agentId: string, day: string): string {
  return `research:${agentId}:${day}`;
}

export function researchRunKey(job: Pick<SlotAttemptJob, 'agentId' | 'day' | 'attempt'>): string {
  return `${researchSlotKey(job.agentId, job.day)}:${job.attempt}`;
}

/**
 * The research attempts due now, per user, for the plan to interleave with the
 * scans. `assignments` are the users whose assigned agent is active. `nextAttempt` is the scans' own rule (D69).
 */
export async function planResearch(input: {
  assignments: ResearchAssignmentRow[];
  sessions: Session[];
  now: Date;
  nextAttempt: (history: Awaited<ReturnType<typeof listSlotAttempts>>, slot: Pick<DueSlot, 'until'>, now: Date) => number | null;
}): Promise<{ due: number; jobs: Map<string, SlotAttemptJob[]> }> {
  const jobs = new Map<string, SlotAttemptJob[]>();
  let due = 0;
  for (const assignment of input.assignments) {
    for (const slot of dueSlots(RESEARCH_SCHEDULE, input.sessions, input.now)) {
      due += 1;
      const key = researchSlotKey(assignment.agent_id, slot.day);
      const attempt = input.nextAttempt(await listSlotAttempts(assignment.agent_id, key, 'research'), slot, input.now);
      if (attempt === null) continue;
      const list = jobs.get(assignment.user_id) ?? [];
      list.push({
        kind: 'research',
        userId: assignment.user_id,
        agentId: assignment.agent_id,
        day: slot.day,
        slot: slot.slot,
        attempt,
        until: slot.until.toISOString(),
      });
      jobs.set(assignment.user_id, list);
    }
  }
  return { due, jobs };
}

/** Refusals that are the day's answer: nothing to retry. */
const FINAL_REFUSALS = new Set<string>([...RESEARCH_REFUSALS, ...PAYER_REFUSALS]);

/** One research attempt, on the worker. Never throws: the run records what happened. */

export async function runResearchAttempt(job: SlotAttemptJob, deps: { ai: AiClient; now?: () => Date }): Promise<void> {
  const now = (deps.now ?? (() => new Date()))();
  const runKey = researchRunKey(job);
  const claim = await claimRun({ userId: job.userId, agentId: job.agentId, kind: 'research', runKey, trigger: 'schedule' });
  if (!claim.claimed) return;
  const runId = claim.runId as string;
  if (now.getTime() >= Date.parse(job.until)) {
    await finishRun(runId, 'skipped', { reason: 'window_closed' });
    return;
  }
  const hold = await accountHold(job.userId);
  if (hold !== null) {
    await finishRun(runId, 'skipped', { reason: hold });
    return;
  }
  try {
    const started = await deps.ai.startResearch({ user_id: job.userId, trigger: 'schedule' });
    await finishRun(runId, 'ok', { researchRunId: started.run_id, holdings: started.holdings });
  } catch (error) {
    const code =
      error instanceof AiServiceError
        ? (error.body as { detail?: { code?: string } } | undefined)?.detail?.code
        : undefined;
    if (error instanceof AiServiceError && error.status === 409 && code && FINAL_REFUSALS.has(code)) {
      await finishRun(runId, 'skipped', { reason: code });
      return;
    }
    const detail = error instanceof Error ? error.message : String(error);
    logger().warn({ runKey, err: error }, 'scheduled_research.attempt_failed');
    // A model that is not configured is the installation's answer, not a passing fault.
    const retryable = !(error instanceof AiServiceError && error.status === 503);
    await finishRun(runId, 'failed', { cause: 'research_failed', retryable, error: detail });
  }
}

/** Pushes past the default floor, as a scan that gave up does: research the user set did not finish. */
export const RESEARCH_STOPPED_SEVERITY = 'high';

/** The words for a stop the user is told about; a failure is `failed`. */
export type ToldResearchStop = (typeof RESEARCH_STOPS_TOLD)[number] | 'failed';

/** Whether a run that ended so is told, and as what; null when it is not told (D445). */
export function toldStop(researchStatus: 'done' | 'failed', stop: string | null): ToldResearchStop | null {
  if (researchStatus === 'failed' && (stop === null || !(RESEARCH_STOPS as readonly string[]).includes(stop))) {
    return 'failed';
  }
  if (stop === null) return null;
  if (!(RESEARCH_STOPS as readonly string[]).includes(stop)) return 'failed';
  return (RESEARCH_STOPS_TOLD as readonly string[]).includes(stop) ? (stop as ToldResearchStop) : null;
}

/** The day a research attempt was for, from its key (`research:<agent>:<day>:<n>`). */
function dayOf(runKey: string): string {
  return runKey.split(':')[2] ?? runKey;
}

export interface SettledResearch {
  settled: number;
  degraded: number;
  told: number;
}

/**
 * D445: learn how each scheduled research run ended. Its attempt's `runs` row
 * said `ok` from the 202 alone; now a run that stopped is `degraded` (`failed`
 * when the run itself failed), and a stop only the user can end is said once,
 * through `fanOut`, so quiet hours and a mute hold it for the digest, where it
 * is a line of its own (`ref_kind` `research`, never counted as a scan that
 * gave up). Runs from the proposal sweep, every 15 minutes. Never throws.
 */
export async function settleScheduledResearch(notifier: Notifier, now: Date = new Date()): Promise<SettledResearch> {
  const result: SettledResearch = { settled: 0, degraded: 0, told: 0 };
  let rows: ResearchAttemptToSettleRow[];
  try {
    rows = await listResearchAttemptsToSettle();
  } catch (error) {
    logger().warn({ err: error }, 'scheduled_research.settle_list_failed');
    return result;
  }
  for (const row of rows) {
    try {
      const failed = row.research_status === 'failed';
      const status = failed ? 'failed' : row.stop !== null ? 'degraded' : 'ok';
      const settled = await settleResearchAttempt(row.run_id, status, {
        researchStatus: row.research_status,
        stop: row.stop,
        rated: row.rated,
        holdings: row.holdings,
      });
      if (!settled) continue;
      result.settled += 1;
      if (status !== 'ok') result.degraded += 1;
      const told = toldStop(row.research_status, row.stop);
      if (told === null) continue;
      if (await reportStopped(row, told, notifier, now)) result.told += 1;
    } catch (error) {
      // One account's run must not stop the others'.
      logger().warn({ err: error, runId: row.run_id }, 'scheduled_research.settle_failed');
    }
  }
  if (result.settled > 0) logger().info({ ...result }, 'scheduled_research.settled');
  return result;
}

/** The notice in `language`. */
function stoppedNotice(row: ResearchAttemptToSettleRow, told: ToldResearchStop, language: string): NoticeText {
  const messages = messagesFor(language).scheduledResearch;
  return messages.stopped(row.agent_name, dayOf(row.run_key), row.rated, row.holdings, messages.stops[told]);
}

async function reportStopped(
  row: ResearchAttemptToSettleRow,
  told: ToldResearchStop,
  notifier: Notifier,
  now: Date,
): Promise<boolean> {
  const [settings, user] = await Promise.all([getOrCreateUserSettings(row.user_id), getUser(row.user_id)]);
  // An account closed (D264) or disabled (D239) since the run began is told nothing more.
  if (user?.status !== 'active') return false;
  const localized: LocalizedTexts = {};
  for (const language of UI_LANGUAGES) {
    if (language !== 'en') localized[language] = stoppedNotice(row, told, language);
  }
  const sent = await fanOut(
    row.user_id,
    row.agent_id,
    [
      {
        refKind: 'research',
        refId: row.run_id,
        severity: RESEARCH_STOPPED_SEVERITY,
        ...stoppedNotice(row, told, 'en'),
        localized,
      },
    ],
    settingsForNotification(settings, user.timezone),
    notifier,
    now,
  );
  logger().warn({ runId: row.run_id, stop: told, pushed: sent.pushed, deferred: sent.deferred }, 'scheduled_research.stopped');
  return sent.pushed + sent.deferred > 0;
}
