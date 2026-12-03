/**
 * Local scheduler.
 *
 * In Kubernetes a CronJob posts to /internal/runs and this timer is disabled
 * (SCHEDULER_ENABLED=false), so there is never more than one trigger path for a
 * given run - see DESIGN.md section 2. Both paths go through the same HTTP
 * endpoint, and that endpoint - not this file - decides whether a trigger is a
 * repeat. The timers here are deliberately dumber than the cadence they produce:
 * they ask often, and the run key answers.
 */

import type { Config } from './config.js';
import { logger } from './logger.js';
import { EVERY_ACTIVE_USER, USER_KINDS } from './runKinds.js';

/**
 * How often each kind is offered the chance to run.
 *
 * Both are more frequent than the work they trigger, which is intentional. The
 * run-key bucket collapses the extras, so a missed tick costs at most one
 * interval rather than a whole day - the failure mode of a timer that fires
 * exactly once per period is that a restart at the wrong moment skips it
 * silently, and a silently skipped run looks exactly like a quiet market.
 */
// Exported for test/cronJobContract.test.ts: in a cluster the CronJobs in
// infra/k8s/base/cronjobs.yaml replace this timer, and must ask at this rhythm.
export const INTERVALS_MS: Record<string, number> = {
  snapshot: 60 * 60 * 1000,
  portfolio_scan: 15 * 60 * 1000,
  news_collect: 15 * 60 * 1000,
  // Hourly against a daily bucket: the extras cost one HTTP request each and
  // mean a restart cannot skip the day's history.
  backfill: 60 * 60 * 1000,
  // Matches its run bucket rather than firing more often than it: unlike a scan,
  // a repeated sweep has nothing to collapse - it is already idempotent, since a
  // proposal already marked expired produces no transition.
  proposal_sweep: 15 * 60 * 1000,
  // Hourly against a daily bucket, like backfill: a restart cannot skip a day's
  // sweep, and an ask whose day is already swept writes nothing.
  auth_sweep: 60 * 60 * 1000,
  // Hourly against an hourly bucket (D264): an account goes within the hour
  // after its date, and an hour with nothing due reads one partial index.
  account_erase: 60 * 60 * 1000,
  // Hourly against a daily bucket, like backfill and for the same reason: the
  // extras cost one HTTP request each, and a restart at the wrong moment cannot
  // swallow the day's digest - which, unlike a skipped scan, cannot be caught
  // up later, because the findings it would have carried are already marked.
  daily_digest: 60 * 60 * 1000,
  // Hourly against a daily bucket, like backfill. Most days it finds nothing to
  // do and returns without an upstream request, so the extras are cheap.
  instrument_metadata: 60 * 60 * 1000,
  // Hourly, against a quarter: `startRescreen` rescreens only when the snapshot
  // last loaded is RESCREEN_DUE_DAYS old, and a not-due ask writes nothing. A
  // quarterly timer would be the once-per-period trigger a restart swallows.
  universe_rescreen: 60 * 60 * 1000,
  // Hourly against a daily bucket, like backfill: a failed screen is retried
  // within the hour, and a claimed day answers without a request.
  new_listings: 60 * 60 * 1000,
  // Hourly against a daily bucket, like the new-listings screen: a failed
  // EDGAR search is retried within the hour, a claimed day asks nothing.
  upcoming_ipos: 60 * 60 * 1000,
  // Every 15 minutes against a 15-minute bucket (D69): a slot's window is hours
  // long, so a missed ask is caught up by the next; the plan enqueues nothing
  // most of the time, and nothing at all where scheduled scans are off (D71).
  agent_scans: 15 * 60 * 1000,
  // Every minute against a one-minute bucket (D401): a trade approved for the
  // open fills within a minute of it. Nothing due answers without a run row.
  open_approvals: 60 * 1000,
  // Hourly against an hourly bucket (D439): each reading is a point of the
  // pace, and a missed hour is one point fewer, not a day without a warning.
  credit_watch: 60 * 60 * 1000,
};

/** Stagger the first run of each kind so a restart does not fire both at once. */
const FIRST_RUN_DELAY_MS: Record<string, number> = {
  // Backfill goes first: a scan that runs before the history exists finds
  // nothing and says so, which is correct and useless.
  backfill: 8_000,
  snapshot: 20_000,
  portfolio_scan: 40_000,
  // Before the scans, which will read what it stores.
  news_collect: 35_000,
  proposal_sweep: 55_000,
  // Out of everyone's way: it reads nothing the others write.
  auth_sweep: 58_000,
  // Out of everyone's way too; nothing waits on it.
  account_erase: 59_000,
  // Last: the digest reports on what the scan and the sweep just did, so
  // running it first would describe the previous cycle.
  daily_digest: 70_000,
  // After backfill and before the scan: naming an instrument changes nothing
  // the analysis reads, so it only has to stay out of the way of what does.
  instrument_metadata: 30_000,
  // After the scans, before the digest; most asks are "not due".
  universe_rescreen: 65_000,
  // Beside the rescreen, which writes the same table; nothing waits on either.
  new_listings: 67_000,
  // After the new-listings screen, so a listing it admits is marked `listed`
  // the same day; nothing waits on either.
  upcoming_ipos: 68_000,
  // After backfill and the snapshot, before the portfolio scan: a scan reads prices.
  agent_scans: 25_000,
  // Before the digest, which stays last; nothing waits on it and it reads nothing the others write.
  credit_watch: 66_000,
};

const timers: NodeJS.Timeout[] = [];

export function startScheduler(config: Config): void {
  if (process.env.SCHEDULER_ENABLED === 'false') {
    logger().info('local scheduler disabled; expecting an external trigger');
    return;
  }

  for (const [kind, intervalMs] of Object.entries(INTERVALS_MS)) {
    const trigger = () => triggerRun(config, kind);
    timers.push(setInterval(trigger, intervalMs));
    setTimeout(trigger, FIRST_RUN_DELAY_MS[kind] ?? 10_000).unref();
    logger().info({ kind, intervalMs }, 'scheduled run registered');
  }
}

/**
 * What the timer asks for: a user's kind for every active user (D161), the
 * installation's kind for nobody. Exported for the CronJob contract test.
 */
export function triggerBody(kind: string): { kind: string; trigger: string; for?: string } {
  return USER_KINDS.has(kind) ? { kind, trigger: 'scheduler', for: EVERY_ACTIVE_USER } : { kind, trigger: 'scheduler' };
}

async function triggerRun(config: Config, kind: string): Promise<void> {
  try {
    const response = await fetch(`http://127.0.0.1:${config.ORCHESTRATOR_PORT}/internal/runs`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-internal-key': config.INTERNAL_API_KEY },
      body: JSON.stringify(triggerBody(kind)),
    });
    const body = (await response.json()) as { status?: string; reason?: string };
    // 'skipped' is the common case and is not a problem: it means the bucket has
    // already been served. Logged at debug so the ordinary path stays quiet.
    const log = logger();
    if (body.status === 'skipped') log.debug({ kind, reason: body.reason }, 'scheduled run skipped');
    else log.info({ kind, status: body.status }, 'scheduled run');
  } catch (error) {
    logger().warn({ kind, err: error }, 'scheduled run trigger failed');
  }
}

export function stopScheduler(): void {
  while (timers.length) clearInterval(timers.pop());
}
