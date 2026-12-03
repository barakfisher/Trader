/**
 * Every view has an address.
 *
 * Until M6 the app had one URL: a reload landed on the portfolio, a view could
 * not be bookmarked or sent, and the browser's back button left the app. The
 * routes are declared in code rather than generated from files: nine routes do
 * not need a build step, and code keeps them in one place a reader can see.
 *
 * The router only renders once the session is known (`App.tsx`), so a signed-out
 * visitor to `/settings` sees the sign-in screen at `/settings`, and lands on
 * settings after signing in.
 */

import {
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
  redirect,
  type RouterHistory,
} from '@tanstack/react-router';

import { CreditOutageBanner } from './components/CreditOutageBanner.tsx';
import { CreditWarningBanner } from './components/CreditWarningBanner.tsx';
import { DeletionCancelledBanner } from './components/DeletionCancelledBanner.tsx';
import { SpendReminder } from './components/SpendIndicator.tsx';
import { AppBar } from './components/AppBar.tsx';
import { BottomBar } from './components/BottomBar.tsx';
import { ConceptDialog } from './components/ConceptDialog.tsx';
import { AgentPage } from './pages/AgentPage.tsx';
import { AgentsPage } from './pages/AgentsPage.tsx';
import { AdminPage } from './pages/AdminPage.tsx';
import { AskPage } from './pages/AskPage.tsx';
import { DashboardPage } from './pages/DashboardPage.tsx';
import { HoldingPage } from './pages/HoldingPage.tsx';
import { InsightsPage } from './pages/InsightsPage.tsx';
import { ProposalPage } from './pages/ProposalPage.tsx';
import { SettingsPage } from './pages/SettingsPage.tsx';
import { TargetsPage } from './pages/TargetsPage.tsx';
import { ResearchPage } from './pages/ResearchPage.tsx';
import { feedFiltersFrom } from './lib/feedFilters.ts';
import { isLegacyFeedAddress } from './lib/insightsTab.ts';

const rootRoute = createRootRoute({
  component: () => (
    <>
      {/* One bar for every page (UX2): it was the dashboard's own header, so
          every other page needed a way back to it. */}
      <AppBar />
      {/* D246: from five days before the key runs out, once a day until dismissed. */}
      <SpendReminder />
      {/* D437: OpenRouter is refusing a key for lack of credit, so nothing runs. */}
      <CreditOutageBanner />
      <CreditWarningBanner />
      {/* D264: this sign-in cancelled the account's deletion. */}
      <DeletionCancelledBanner />
      <Outlet />
      <BottomBar />
      {/* Mounted beside the routes rather than inside the feed: it is an
          overlay, and a concept opened from one view must not be unmounted by
          navigating to another. It renders nothing while no concept is open. */}
      <ConceptDialog />
    </>
  ),
  // An address the app does not know is not an error page worth building for
  // a one-account app: it is the portfolio.
  notFoundComponent: DashboardPage,
});

const routeTree = rootRoute.addChildren([
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/',
    component: DashboardPage,
    // The feed moved to Insights (UX3); a link to the dashboard's filtered
    // feed still lands on that feed, filtered the same way.
    beforeLoad: ({ search }) => {
      if (isLegacyFeedAddress(search)) {
        throw redirect({
          to: '/insights',
          search: { tab: 'observations', ...feedFiltersFrom(search) },
          replace: true,
        });
      }
    },
  }),
  createRoute({ getParentRoute: () => rootRoute, path: '/insights', component: InsightsPage }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/holdings/$holdingId',
    component: HoldingPage,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/ask',
    component: AskPage,
    // A proposal drafted in Ask links back to its conversation (D393).
    validateSearch: (search: Record<string, unknown>): { conversation?: string } =>
      typeof search.conversation === 'string' ? { conversation: search.conversation } : {},
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/proposals',
    // The inbox is the Insights page's Proposals tab (decision 134); a link to
    // it, or a bookmark, still lands on it. A single proposal is still a page.
    beforeLoad: () => {
      throw redirect({ to: '/insights', search: { tab: 'proposals' }, replace: true });
    },
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/proposals/$proposalId',
    component: ProposalPage,
  }),
  createRoute({ getParentRoute: () => rootRoute, path: '/targets', component: TargetsPage }),
  createRoute({ getParentRoute: () => rootRoute, path: '/agents', component: AgentsPage }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: '/agents/$agentId',
    component: AgentPage,
  }),
  createRoute({ getParentRoute: () => rootRoute, path: '/research', component: ResearchPage }),
  createRoute({ getParentRoute: () => rootRoute, path: '/settings', component: SettingsPage }),
  createRoute({ getParentRoute: () => rootRoute, path: '/admin', component: AdminPage }),
]);

/** `history` is for tests, which render at an address without a browser. */
export function createAppRouter(history?: RouterHistory) {
  return createRouter({ routeTree, history });
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}
