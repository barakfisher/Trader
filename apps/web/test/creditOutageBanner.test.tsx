// @vitest-environment jsdom
/**
 * The banner for a key OpenRouter is refusing for lack of credit (D437): which
 * key and which limit, on every screen, for as long as the outage is open - and
 * nothing at all when no key is refused.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, configure, screen, waitFor } from '@testing-library/react';
import { createMemoryHistory } from '@tanstack/react-router';

import { CREDIT_LIMIT_KINDS, type CreditOutage } from '@traders/shared';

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

const SINCE = '2026-11-25T21:19:00.000Z';

function serve(outages: CreditOutage[]) {
  get.mockImplementation((path: string) =>
    path === '/settings/credit-outages' ? Promise.resolve({ outages }) : new Promise(() => {}),
  );
}

function renderAt(path: string, role: 'user' | 'admin' = 'user') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }));
  const result = renderWithServerState(<App router={router} />);
  act(() => {
    result.root.auth.user = { id: 'u', baseCurrency: 'USD', timezone: 'Asia/Jerusalem', role } as never;
    result.root.auth.initialised = true;
  });
  return result;
}

beforeEach(() => {
  vi.clearAllMocks();
  window.scrollTo = () => {};
});
afterEach(cleanup);

describe('the credit outage banner (D437)', () => {
  it.each(CREDIT_LIMIT_KINDS)("names the user's own key and the %s limit that ran out", async (limit) => {
    serve([{ key: 'own_key', limit, since: SINCE }]);
    renderAt('/research');
    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain(en.creditOutage.own_key[limit]);
    // How long ago, with the exact time behind it.
    const since = screen.getByText(/^First refused /);
    expect(since.getAttribute('title')).toBe(formatExactTime(SINCE));
  });

  it("shows the admin the installation's key beside their own, each with its own limit", async () => {
    serve([
      { key: 'installation', limit: 'account', since: SINCE },
      { key: 'own_key', limit: 'key', since: SINCE },
    ]);
    renderAt('/settings', 'admin');
    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain(en.creditOutage.installation.account);
    expect(banner.textContent).toContain(en.creditOutage.own_key.key);
  });

  it('says a different thing for each key and each limit', () => {
    const sentences = [...Object.values(en.creditOutage.installation), ...Object.values(en.creditOutage.own_key)];
    expect(new Set(sentences).size).toBe(sentences.length);
  });

  it('shows nothing when no key is refused', async () => {
    serve([]);
    renderAt('/research');
    await waitFor(() => expect(get).toHaveBeenCalledWith('/settings/credit-outages'));
    // The page has drawn with the answer in hand, and there is still no banner.
    await screen.findAllByRole('navigation', { name: en.nav.label });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('asks nothing before anybody is signed in', () => {
    serve([{ key: 'own_key', limit: 'key', since: SINCE }]);
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/research'] }));
    renderWithServerState(<App router={router} />);
    expect(get).not.toHaveBeenCalledWith('/settings/credit-outages');
  });
});
