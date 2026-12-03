// @vitest-environment jsdom
/**
 * The banner for a key whose credit is running low (D440, D441): whose key,
 * what is left, the days, which limit and the remedy - and nothing for a key
 * that is already refused, or when no key is low.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, configure, screen, waitFor } from '@testing-library/react';
import { createMemoryHistory } from '@tanstack/react-router';

import type { CreditOutage, CreditWarning } from '@traders/shared';

configure({ asyncUtilTimeout: 5_000 });
vi.setConfig({ testTimeout: 15_000 });

const get = vi.fn();

vi.mock('../src/api/client.ts', async () => {
  const actual = await vi.importActual<typeof import('../src/api/client.ts')>('../src/api/client.ts');
  return { ...actual, api: { get, post: vi.fn(), put: vi.fn(), delete: vi.fn(), postForm: vi.fn() } };
});

const { App } = await import('../src/App.tsx');
const { createAppRouter } = await import('../src/router.tsx');
const { renderWithServerState } = await import('./serverStateHarness.tsx');
const { default: en } = await import('../src/i18n/locales/en.json');
const { formatExactTime } = await import('../src/lib/relativeTime.ts');

const READ_AT = '2026-12-03T13:43:00.000Z';

function warning(overrides: Partial<CreditWarning> = {}): CreditWarning {
  return {
    key: 'installation',
    level: 1,
    binding: 'account',
    remainingMicroUsd: 4_800_000,
    daysLeft: '14.37',
    readAt: READ_AT,
    ...overrides,
  };
}

function serve(warnings: CreditWarning[], outages: CreditOutage[] = []) {
  get.mockImplementation((path: string) => {
    if (path === '/settings/credit-warnings') return Promise.resolve({ warnings });
    if (path === '/settings/credit-outages') return Promise.resolve({ outages });
    return new Promise(() => {});
  });
}

function renderAt(path: string, role: 'user' | 'admin' = 'admin') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }));
  const result = renderWithServerState(<App router={router} />);
  act(() => {
    result.root.auth.user = { id: 'u', baseCurrency: 'USD', timezone: 'Asia/Jerusalem', role } as never;
    result.root.auth.initialised = true;
  });
  return result;
}

async function settled() {
  await waitFor(() => expect(get).toHaveBeenCalledWith('/settings/credit-warnings'));
  await screen.findAllByRole('navigation', { name: en.nav.label });
  await act(async () => {
    await Promise.resolve();
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  window.scrollTo = () => {};
});
afterEach(cleanup);

describe('the credit warning banner (D440)', () => {
  it("says the installation's key, what is left, the days, the remedy and when it was read", async () => {
    serve([warning()]);
    renderAt('/research');
    const line = await screen.findByText(/The installation's OpenRouter key has \$4\.80 left\./);
    expect(line.textContent).toContain('About 14.4 days');
    expect(line.textContent).toContain(en.creditWarning.remedy.account);
    expect(screen.getByText(/^Read /).getAttribute('title')).toBe(formatExactTime(READ_AT));
  });

  it("says one line for the admin's two keys on one account, and the key's remedy for a key limit", async () => {
    serve([warning({ key: 'both' }), warning({ key: 'own_key', binding: 'key', daysLeft: null })]);
    renderAt('/settings');
    await screen.findByText(/share|spend from one account/);
    const own = screen.getByText(/Your own OpenRouter key has/);
    expect(own.textContent).toContain(en.creditWarning.remedy.key);
    // Nothing spent: no days, rather than infinite or zero.
    expect(own.textContent).not.toContain('days');
  });

  it('is left out for a key OpenRouter is already refusing: the outage banner says that', async () => {
    serve([warning()], [{ key: 'installation', limit: 'account', since: READ_AT }]);
    renderAt('/research');
    await screen.findByRole('alert');
    await settled();
    expect(screen.queryByText(/OpenRouter key has/)).toBeNull();
  });

  it('shows nothing when no key is low, and asks nothing before anybody is signed in', async () => {
    serve([]);
    renderAt('/research');
    await settled();
    expect(screen.queryByText(/OpenRouter key has/)).toBeNull();
    cleanup();
    vi.clearAllMocks();

    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/research'] }));
    renderWithServerState(<App router={router} />);
    expect(get).not.toHaveBeenCalledWith('/settings/credit-warnings');
  });

  it('says a different thing for each key and each limit', () => {
    const sentences = [en.creditWarning.installation, en.creditWarning.own_key, en.creditWarning.both];
    expect(new Set(sentences).size).toBe(3);
    expect(en.creditWarning.remedy.account).not.toBe(en.creditWarning.remedy.key);
  });
});
