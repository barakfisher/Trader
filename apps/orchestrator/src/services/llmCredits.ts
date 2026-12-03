/**
 * The installation's provider balance on the Admin page (D44, D360): what is
 * left of the credit that pays the admin's calls. The models themselves are
 * chosen per user, the admin included, on the agent pages and in Settings.
 */

import type { AdminLlmCreditsResponse } from '@traders/shared';
import type { LlmCreditsResponse } from '@traders/shared/ai';

export function toAdminLlmCredits(body: LlmCreditsResponse): AdminLlmCreditsResponse {
  return {
    provider: body.provider,
    credits: body.credits
      ? {
          purchasedUsd: body.credits.purchased_usd,
          usedUsd: body.credits.used_usd,
          remainingUsd: body.credits.remaining_usd,
        }
      : null,
    // The last hourly reading of the installation's key (D442), as the warning computed it.
    watch: body.watch
      ? {
          readAt: body.watch.read_at,
          outcome: body.watch.outcome,
          keyLimitMicroUsd: body.watch.key_limit_micro_usd,
          keyRemainingMicroUsd: body.watch.key_remaining_micro_usd,
          accountRemainingMicroUsd: body.watch.account_remaining_micro_usd,
          remainingMicroUsd: body.watch.remaining_micro_usd,
          binding: body.watch.binding,
          paceMicroUsdPerDay: body.watch.pace_micro_usd_per_day,
          paceBasis: body.watch.pace_basis,
          daysLeft: body.watch.days_left,
        }
      : null,
  };
}
