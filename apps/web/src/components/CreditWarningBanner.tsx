import { observer } from 'mobx-react-lite';
import { AlertTriangle } from 'lucide-react';

import type { CreditOutage, CreditWarning } from '@traders/shared';

import { useTranslation } from '../i18n/index.ts';
import { formatNumber } from '../i18n/format.ts';
import { formatMicroUsdCents } from '../lib/llmCalls.ts';
import { formatAge, formatExactTime } from '../lib/relativeTime.ts';
import { useCreditOutagesQuery, useCreditWarningsQuery } from '../queries/settings.ts';
import { useStore } from '../stores/context.tsx';

/**
 * A key whose credit is running low, said under the top bar on every screen
 * until it is topped up (D440, D441): whose key, what the latest hourly reading
 * left, which limit binds, the days at the last week's pace, and the remedy.
 * Level 2 (under $1 or a day) reads as the loss color, level 1 as a warning.
 *
 * Not shown for a key OpenRouter is already refusing: the outage banner above
 * says that, and "running low" beside "ran out" would only contradict it.
 * The server decides whose keys these are, as for the outages.
 */
export const CreditWarningBanner = observer(function CreditWarningBanner() {
  const { auth } = useStore();
  const { t } = useTranslation();
  const signedIn = auth.user !== null;
  const warnings = useCreditWarningsQuery(signedIn).data;
  const outages = useCreditOutagesQuery(signedIn).data;
  const shown = (warnings ?? []).filter((warning) => !refused(warning, outages ?? []));
  if (shown.length === 0) return null;
  const urgent = shown.some((warning) => warning.level === 2);
  return (
    <div
      role="status"
      className={urgent ? 'border-b border-loss/40 bg-loss/10' : 'border-b border-warn/40 bg-warn/10'}
    >
      <ul className="mx-auto max-w-7xl space-y-2 px-4 py-2 text-sm sm:px-6">
        {shown.map((warning) => (
          <li key={warning.key} className={`flex items-start gap-3 ${warning.level === 2 ? 'text-loss' : 'text-warn'}`}>
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <p className="min-w-0 flex-1">
              {t(`creditWarning.${warning.key}`, { remaining: formatMicroUsdCents(warning.remainingMicroUsd) })}{' '}
              {warning.daysLeft !== null &&
                t('creditWarning.days', {
                  days: formatNumber(Number(warning.daysLeft), { maximumFractionDigits: 1 }),
                })}{' '}
              {t(`creditWarning.remedy.${warning.binding}`)}{' '}
              {/* The age is enough to read; the exact time is there for whoever wants it. */}
              <span className="text-text-muted" title={formatExactTime(warning.readAt)}>
                {t('creditWarning.readAt', { age: formatAge(warning.readAt) })}
              </span>
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
});

/** Whether a warning's key is one OpenRouter is refusing now. */
function refused(warning: CreditWarning, outages: CreditOutage[]): boolean {
  return outages.some((outage) => warning.key === 'both' || outage.key === warning.key);
}
