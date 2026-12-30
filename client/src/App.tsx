import { QueryClientProvider } from "@tanstack/react-query";
import { Component, type ErrorInfo, type ReactNode, useEffect } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";

import { AppLayout } from "./components/AppLayout";
import { AgentActionHost } from "./components/AgentActionHost";
import { RouterBridgeSync } from "./components/RouterBridgeSync";
import { StudioSectionRedirect } from "./components/StudioSectionRedirect";
import { TicketRouteResolver } from "./components/TicketRouteResolver";
import { TicketAgentActions } from "./components/TicketAgentActions";
import { TicketTabRedirect } from "./components/TicketTabRedirect";
import { McpGatewayPage } from "./pages/McpGatewayPage";
import { LegacyKnowledgeRedirect, MemoryPage } from "./pages/MemoryPage";
import { BaxterChatPage } from "./pages/BaxterChatPage";
import { BranchTriagePage } from "./pages/BranchTriagePage";
import { ReviewPage } from "./pages/ReviewPage";
import { SchedulePage } from "./pages/SchedulePage";
import { Dashboard } from "./pages/Dashboard";
import { TicketPage } from "./pages/TicketPage";
import { EditorPage } from "./pages/EditorPage";
import { HomePage } from "./pages/HomePage";
import { InitiativeDriveRoute } from "./pages/InitiativeDrivePage";
import { InitiativePlanRoute } from "./pages/InitiativePlanPage";
import { WorkItemsPage } from "./pages/WorkItemsPage";
import { InitiativesPage } from "./pages/InitiativesPage";
import { InitiativeSuggestionsPage } from "./pages/InitiativeSuggestionsPage";
import { MachinePage } from "./pages/MachinePage";
import { StudioPage } from "./pages/StudioPage";
import { LegacyInstancesRedirect, WorkspacesPage } from "./pages/WorkspacesPage";
import { ViewPage } from "./pages/ViewPage";
import { viewIdFromPath } from "./lib/appNavigation";
import { navigateToPage, pageFromPath } from "./lib/useAppNavigation";
import { installBackgroundPolling } from "./api/backgroundPolling";
import { createQueryClient } from "./api/queryClient";
import { toastActionFailed } from "./state/toastStore";
import { QueueStatusProvider } from "./state/QueueStatusContext";
import { LoadFailed } from "./components/garden/GardenState";
import { Button } from "./components/ui/Button";
import "./index.css";

const queryClient = createQueryClient();

class PageErrorBoundary extends Component<
  { children: ReactNode; resetKey: string },
  { error: Error | null }
> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(prevProps: { resetKey: string }) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Page render failed", error, info);
    // The fallback below explains this page; the toast is what an operator who
    // has already navigated away still sees, and what puts the failure in the
    // same place as every other one.
    toastActionFailed("Page render", error);
  }

  render() {
    if (this.state.error) {
      return (
        <LoadFailed
          what="This page"
          error={this.state.error}
          onRetry={async () => this.setState({ error: null })}
          wayBack={
            <Button
              variant="secondary"
              onClick={() => {
                navigateToPage("home");
                this.setState({ error: null });
              }}
            >
              Back to Home
            </Button>
          }
        />
      );
    }
    return this.props.children;
  }
}

export function AppShell() {
  const location = useLocation();
  /**
   * One boundary key per destination. `pageFromPath` answers `"home"` for every
   * path it does not recognise, so keying on it alone gives every view route —
   * and the Home page they escape to — a single shared key: a crash in one view
   * stays on screen in the next, and on the page whose job is to be the way out.
   * The view id is appended rather than substituted, so the non-view pages keep
   * the distinct keys they already had.
   */
  const viewId = viewIdFromPath(location.pathname);
  const errorBoundaryKey = viewId ? `view:${viewId}` : pageFromPath(location.pathname);

  return (
    <QueueStatusProvider>
      <AppLayout>
        <PageErrorBoundary resetKey={errorBoundaryKey}>
          <Routes>
            <Route path="/" element={<HomePage />} />
            <Route path="/chat/:sessionId?" element={<BaxterChatPage />} />
            <Route path="/console" element={<Dashboard />} />
            <Route path="/work-items" element={<WorkItemsPage />} />
            <Route path="/initiatives" element={<InitiativesPage />} />
            <Route path="/initiatives/suggest" element={<InitiativeSuggestionsPage />} />
            <Route path="/initiatives/:initiativeId" element={<InitiativePlanRoute />} />
            <Route path="/initiatives/:initiativeId/drive/:sessionId?" element={<InitiativeDriveRoute />} />
            <Route path="/tickets/:ticketId" element={<TicketTabRedirect />} />
            <Route
              path="/tickets/:ticketId/:artifactTab"
              element={
                <TicketRouteResolver>
                  <TicketAgentActions />
                  <TicketPage />
                </TicketRouteResolver>
              }
            />
            <Route path="/studio" element={<StudioSectionRedirect />} />
            {/* Ticket Studio was retired: Baxter chat scopes a ticket tree as a plan now. */}
            <Route path="/studio/tickets/*" element={<Navigate to="/chat" replace />} />
            <Route path="/studio/:studioSection/:resourceId/*" element={<StudioPage />} />
            <Route path="/studio/:studioSection/*" element={<StudioPage />} />
            <Route path="/editor/*" element={<EditorPage />} />
            {/* The Queue is Machine's Lanes tab now; old links and bookmarks land there. */}
            <Route path="/queue/*" element={<Navigate to="/machine/lanes" replace />} />
            <Route path="/machine/*" element={<MachinePage />} />
            <Route path="/mcp" element={<McpGatewayPage />} />
            <Route path="/memory/*" element={<MemoryPage />} />
            <Route path="/knowledge/*" element={<LegacyKnowledgeRedirect />} />
            <Route path="/workspaces/*" element={<WorkspacesPage />} />
            <Route path="/instances/*" element={<LegacyInstancesRedirect />} />
            <Route path="/review" element={<ReviewPage />} />
            <Route path="/schedule" element={<SchedulePage />} />
            <Route path="/branch-triage" element={<BranchTriagePage />} />
            <Route path="/branch-triage/*" element={<BranchTriagePage />} />
            {/* Before the catch-all, which would otherwise bounce every view
                deep-link back to Home. */}
            <Route path="/view/:viewId" element={<ViewPage />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </PageErrorBoundary>
      </AppLayout>
    </QueueStatusProvider>
  );
}

export function App() {
  // A window on screen but not in use polls once a minute, not every few seconds.
  useEffect(() => installBackgroundPolling(queryClient), []);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <RouterBridgeSync />
        <AgentActionHost />
        <AppShell />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
