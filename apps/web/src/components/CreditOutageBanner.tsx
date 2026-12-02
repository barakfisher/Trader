import { observer } from 'mobx-react-lite';
import { AlertTriangle } from 'lucide-react';

import { useTranslation } from '../i18n/index.ts';
import { formatAge, formatExactTime } from '../lib/relativeTime.ts';
import { useCreditOutagesQuery } from '../queries/settings.ts';
import { useStore } from '../stores/context.tsx';

/**
 * A key OpenRouter is refusing for lack of credit, said under the top bar on
 * every screen for as long as it lasts (D437): which key, which limit ran out,
 * and what to do about it. It is the reason scans, research and questions end
 * as "no credit", so it is not dismissed: it goes when OpenRouter answers a call
 * again, which is also when the "credit is back" message is sent.
 *
 * A user sees their own key's outage; the admin, the installation's too. The
 * server decides which, so nothing here is about anybody else's key.
 */
export const CreditOutageBanner = observer(function CreditOutageBanner() {
  const { auth } = useStore();
  const { t } = useTranslation();
  const outages = useCreditOutagesQuery(auth.user !== null).data;
  if (!outages || outages.length === 0) return null;
  return (
    <div role="alert" className="border-b border-loss/40 bg-loss/10">
      <ul className="mx-auto max-w-7xl space-y-2 px-4 py-2 text-sm text-loss sm:px-6">
        {outages.map((outage) => (
          <li key={outage.key} className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <p className="min-w-0 flex-1">
              {t(`creditOutage.${outage.key}.${outage.limit}`)}{' '}
              {/* The age is enough to read; the exact time is there for whoever wants it. */}
              <span className="text-text-muted" title={formatExactTime(outage.since)}>
                {t('creditOutage.since', { age: formatAge(outage.since) })}
              </span>
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
});
