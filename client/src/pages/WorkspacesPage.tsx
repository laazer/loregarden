import { Link, Navigate, useLocation } from "react-router-dom";

import { InstancesTab } from "../components/workspaces/InstancesTab";
import { WorkspacesTab } from "../components/workspaces/WorkspacesTab";
import { PageTopbar } from "../components/TopbarPageSlot";
import { Button } from "../components/ui/Button";
import { InfoLabel } from "../components/ui/InfoLabel";
import { INSTANCES_KEY, INTEGRATION_KEY } from "../hooks/useLocalInstances";
import { usePageRefresh } from "../hooks/usePageRefresh";
import {
  WORKSPACES_TABS,
  workspaceMetricsSlugFromPath,
  workspaceSlugFromPath,
  workspacesPath,
  workspacesTabFromPath,
  type WorkspacesTab as Tab,
} from "../lib/appNavigation";
import { WorkspaceDashboardPage } from "./WorkspaceDashboardPage";
import { WorkspaceMetricsPage } from "./WorkspaceMetricsPage";
import "../components/LocalInstancesModal.css";
import "./WorkspacesPage.css";

const TAB_LABELS: Record<Tab, string> = {
  workspaces: "Workspaces",
  instances: "Instances",
};

/** Everything either tab shows; `["workspaces"]` is the app-wide workspace list. */
const REFRESHED = [
  ["workspaces"],
  ["approvals"],
  ["tickets"],
  ["ticket-status-summary"],
  ["canaries"],
  INSTANCES_KEY,
  INTEGRATION_KEY,
];

/**
 * The workspaces loregarden manages, and the servers running from them.
 *
 * Two tabs, in the URL: the workspace list (add, set up, archive) and the
 * running instances (watch, stop, launch). The topbar modal is the quick view
 * of the second. `/workspaces/<slug>` is one workspace's dashboard, and
 * `/workspaces/<slug>/metrics` its test-time metrics.
 */
export function WorkspacesPage() {
  const location = useLocation();
  const metricsSlug = workspaceMetricsSlugFromPath(location.pathname);
  if (metricsSlug !== null) return <WorkspaceMetricsPage key={metricsSlug} workspaceSlug={metricsSlug} />;
  const dashboardSlug = workspaceSlugFromPath(location.pathname);
  if (dashboardSlug !== null) return <WorkspaceDashboardPage key={dashboardSlug} workspaceSlug={dashboardSlug} />;
  return <WorkspacesTabs pathname={location.pathname} />;
}

/** The two tabs: the workspace list and the running instances. */
function WorkspacesTabs({ pathname }: { pathname: string }) {
  const tab = workspacesTabFromPath(pathname);
  const { refreshing, refresh } = usePageRefresh(REFRESHED);

  return (
    <div className="screen-view screen-view--workspaces">
      <PageTopbar title="Workspaces">
        <InfoLabel label="About Workspaces">
          The repositories loregarden works in, and the servers and clients running from them.
        </InfoLabel>
        <Button
          variant="secondary"
          className="topbar-page-btn"
          disabled={refreshing}
          aria-busy={refreshing}
          onClick={refresh}
        >
          {refreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </PageTopbar>

      <div className="instances-page-body">
        <nav className="workspaces-tabs" aria-label="Workspaces views">
          {WORKSPACES_TABS.map((option) => (
            <Link
              key={option}
              to={workspacesPath(option)}
              className={`workspaces-tab${option === tab ? " active" : ""}`}
              aria-current={option === tab ? "page" : undefined}
            >
              {TAB_LABELS[option]}
            </Link>
          ))}
        </nav>
        {tab === "instances" ? <InstancesTab /> : <WorkspacesTab />}
      </div>
    </div>
  );
}

/** `/instances` was this page's old home; links and bookmarks still land on its tab. */
export function LegacyInstancesRedirect() {
  return <Navigate replace to={workspacesPath("instances")} />;
}
