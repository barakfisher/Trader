/** The account's notification and proposal settings, as the server stores them. */

import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type {
  AccountResetGroup,
  AccountResetInput,
  AccountResetResponse,
  CreditOutage,
  CreditOutagesResponse,
  CreditWarning,
  CreditWarningsResponse,
  KeySpend,
  KeySpendResponse,
  MonthlySpend,
  MonthlySpendResponse,
  OwnLlmKeyResponse,
  SafetyLimitInput,
  SaveOwnLlmKeyRequest,
  UserSettingsResponse,
} from '@traders/shared';

import { api } from '../api/client.ts';
import { queryKeys } from './queryKeys.ts';

export const settingsQuery = queryOptions({
  queryKey: queryKeys.settings,
  queryFn: async () => (await api.get<UserSettingsResponse>('/settings')).settings,
});

export function useSettingsQuery() {
  return useQuery(settingsQuery);
}

/** This month's own-key spend and the user's safety limit (D250), the admin's too (D363). */
export const monthlySpendQuery = queryOptions({
  queryKey: queryKeys.monthlySpend,
  queryFn: async (): Promise<MonthlySpend | null> =>
    (await api.get<MonthlySpendResponse>('/settings/llm-spend')).spend,
});

export function useMonthlySpendQuery() {
  return useQuery(monthlySpendQuery);
}

/**
 * What OpenRouter says the user's own key spent, against the limit that binds
 * first (D247-D250, D281); null for the admin with no key of their own (D363).
 * The server reads OpenRouter at most every 15 minutes per user (D249), so a
 * read on every page load costs nothing.
 */
export function useKeySpendQuery(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.keySpend,
    queryFn: async (): Promise<KeySpend | null> => (await api.get<KeySpendResponse>('/settings/llm-usage')).spend,
    enabled,
  });
}

/** How often the banner asks again: an outage ends by itself, with the first call answered. */
export const CREDIT_OUTAGES_REFETCH_MS = 5 * 60_000;

/**
 * The keys this user's work runs on that OpenRouter is refusing for lack of
 * credit now (D437): their own, and for the admin the installation's too. One
 * read of this app's own table, so it is asked on every screen.
 */
export function useCreditOutagesQuery(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.creditOutages,
    queryFn: async (): Promise<CreditOutage[]> =>
      (await api.get<CreditOutagesResponse>('/settings/credit-outages')).outages,
    enabled,
    refetchInterval: CREDIT_OUTAGES_REFETCH_MS,
  });
}

/** How often the warning banner asks again: a reading is hourly, a top-up shows within one. */
export const CREDIT_WARNINGS_REFETCH_MS = 15 * 60_000;

/**
 * The keys this user's work runs on whose credit is running low (D440, D441),
 * read hourly from OpenRouter by the server: their own, and for the admin the
 * installation's too.
 */
export function useCreditWarningsQuery(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.creditWarnings,
    queryFn: async (): Promise<CreditWarning[]> =>
      (await api.get<CreditWarningsResponse>('/settings/credit-warnings')).warnings,
    enabled,
    refetchInterval: CREDIT_WARNINGS_REFETCH_MS,
  });
}

/** The user's own OpenRouter key (D206): never the key, only its last four and state. */
export const ownLlmKeyQuery = queryOptions({
  queryKey: queryKeys.ownLlmKey,
  queryFn: () => api.get<OwnLlmKeyResponse>('/settings/llm-key'),
});

/** Read once the month is known; the admin may hold a personal key too (D363). */
export function useOwnLlmKeyQuery(enabled: boolean) {
  return useQuery({ ...ownLlmKeyQuery, enabled });
}

/**
 * Save or remove the key. Either decides whether the user's calls can run at
 * all (D245), so the month's card is read again with the key's new state.
 */
export function useSaveOwnLlmKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (apiKey: string) =>
      api.put<OwnLlmKeyResponse>('/settings/llm-key', { apiKey } satisfies SaveOwnLlmKeyRequest),
    onSuccess: (body) => {
      client.setQueryData(queryKeys.ownLlmKey, body);
      void client.invalidateQueries({ queryKey: queryKeys.monthlySpend });
      void client.invalidateQueries({ queryKey: queryKeys.keySpend });
    },
  });
}

export function useRemoveOwnLlmKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api.delete<OwnLlmKeyResponse>('/settings/llm-key'),
    onSuccess: (body) => {
      client.setQueryData(queryKeys.ownLlmKey, body);
      void client.invalidateQueries({ queryKey: queryKeys.monthlySpend });
      void client.invalidateQueries({ queryKey: queryKeys.keySpend });
    },
  });
}

/** Set or clear the user's monthly safety limit on own-key spend (D250). */
export function useSetSafetyLimit() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (limitMicroUsd: number | null) =>
      api.put<SafetyLimitInput>('/settings/llm-safety-limit', { limitMicroUsd } satisfies SafetyLimitInput),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: queryKeys.monthlySpend });
      void client.invalidateQueries({ queryKey: queryKeys.keySpend });
    },
  });
}

/**
 * Reset the signed-in account, by group (task 18; each user's own, D162). Afterwards almost every cached read
 * describes rows that are gone - the portfolio, findings, proposals,
 * agents - so the whole cache is refetched rather than a list of keys that the
 * next feature would have to remember to extend.
 */
export function useResetAccount() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ groups, confirm }: { groups: AccountResetGroup[]; confirm: string }) =>
      api.post<AccountResetResponse>('/account/reset', { groups, confirm } satisfies AccountResetInput),
    onSuccess: () => {
      void client.invalidateQueries();
    },
  });
}
