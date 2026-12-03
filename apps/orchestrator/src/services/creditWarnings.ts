/**
 * The open credit warnings as the banner shows them (D440, D441): one line a
 * key at its highest open level, with what its latest reading left - and one
 * line for the admin's two keys when they spend from one account and its
 * balance binds, as the message said it.
 */

import type { CreditWarning, CreditWarningKey } from '@traders/shared';

import type { OpenCreditWarningRow } from '../db/queries.js';

export function toCreditWarnings(rows: OpenCreditWarningRow[]): CreditWarning[] {
  // The highest open level of each key.
  const highest = new Map<string, OpenCreditWarningRow>();
  for (const row of rows) {
    const owner = row.key_owner ?? 'installation';
    const kept = highest.get(owner);
    if (!kept || row.level > kept.level) highest.set(owner, row);
  }
  const warnings: (CreditWarning & { accountRef: string | null })[] = [];
  for (const row of highest.values()) {
    // A warning whose readings were all deleted has nothing current to say.
    if (row.read_remaining_micro_usd === null || row.read_at === null) continue;
    const key: CreditWarningKey = row.key_owner === null ? 'installation' : 'own_key';
    const binding = row.read_binding ?? row.binding;
    const sameAccount =
      binding === 'account' && row.account_ref !== null
        ? warnings.find((warning) => warning.binding === 'account' && warning.accountRef === row.account_ref)
        : undefined;
    if (sameAccount) {
      sameAccount.key = 'both';
      if (row.level > sameAccount.level) sameAccount.level = row.level;
      continue;
    }
    warnings.push({
      key,
      level: row.level,
      binding,
      remainingMicroUsd: Math.max(0, Number(row.read_remaining_micro_usd)),
      daysLeft: row.read_days_left,
      readAt: row.read_at.toISOString(),
      accountRef: row.account_ref,
    });
  }
  return warnings.map(({ accountRef: _accountRef, ...warning }) => warning);
}
