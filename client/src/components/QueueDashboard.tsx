import { useMemo, useState } from "react";
import { Link } from "react-router-dom";

import baxterHead from "../assets/chat/baxter-head.png";
import { machinePath } from "../lib/appNavigation";
import { useQueueStatus } from "../state/QueueStatusContext";
import { ParallelQueueVisualization } from "./ParallelQueueVisualization";
import { QueueAdvancedControls } from "./QueueAdvancedControls";
import { QueueGitAutomationList } from "./QueueGitAutomation";
import { QueueHistoricalAnalytics } from "./QueueHistoricalAnalytics";
import { QueueHistoryRail } from "./QueueHistoryRail";
import { QueueLaneCount } from "./QueueLaneCount";
import "./QueueDashboard.css";

export interface QueueDashboardProps {
  showAnalytics?: boolean;
  showControls?: boolean;
}

type SidebarTab = "overview" | "history" | "controls" | "analytics";

const TABS: { key: SidebarTab; label: string }[] = [
  { key: "overview", label: "Overview" },
  { key: "history", label: "History" },
  { key: "controls", label: "Controls" },
  { key: "analytics", label: "Analytics" },
];

export function QueueDashboard({
  showAnalytics = true,
  showControls = true,
}: QueueDashboardProps) {
  const { activeRuns, queuedRuns, stats, workspaces, waitingForCapacity } = useQueueStatus();

  const [activeSidebarTab, setActiveSidebarTab] = useState<SidebarTab>("overview");

  const metrics = useMemo(() => {
    const activeCount = stats?.active_count || 0;
    const maxConcurrent = stats?.max_concurrent || 3;

    return {
      totalRuns: (activeRuns?.length || 0) + (queuedRuns?.length || 0),
      utilization: activeCount ? Math.round((activeCount / maxConcurrent) * 100) : 0,
      activeCount,
      queuedCount: stats?.queued_count || 0,
      maxConcurrent,
      waitingForMachine: waitingForCapacity?.length || 0,
    };
  }, [activeRuns, queuedRuns, stats, waitingForCapacity]);

  const visibleTabs = TABS.filter(
    (tab) =>
      (tab.key !== "controls" || showControls) && (tab.key !== "analytics" || showAnalytics),
  );

  const idleCopy = metrics.totalRuns
    ? `${metrics.activeCount} running · ${metrics.queuedCount} queued behind`
    : "All slots open — dispatch a run and Baxter will fetch the queue.";

  return (
    <div className="queue-dashboard">
      <div className="queue-layout">
        <main className="queue-layout-main">
          {/* Capacity is the tab beside this one on the Machine page, so the
              board no longer links out to it. */}
          <ParallelQueueVisualization />
        </main>

        <aside className="queue-rail">
          <div className="queue-rail-card">
            <div className="queue-rail-tabs tab-bar">
              <div className="tab-bar-scroll" role="tablist" aria-label="Queue panels">
                {visibleTabs.map((tab) => (
                  <button
                    key={tab.key}
                    type="button"
                    role="tab"
                    aria-selected={activeSidebarTab === tab.key}
                    className={`tab-btn${activeSidebarTab === tab.key ? " active" : ""}`}
                    onClick={() => setActiveSidebarTab(tab.key)}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="queue-rail-body">
              {activeSidebarTab === "overview" ? (
                <>
                  <div className="queue-rail-heading">Queue status</div>
                  <div className="queue-rail-grid">
                    <div className="queue-rail-tile">
                      <div className="queue-rail-tile-label">Total runs</div>
                      <div className="queue-rail-tile-value">{metrics.totalRuns}</div>
                    </div>
                    <div className="queue-rail-tile">
                      <div className="queue-rail-tile-label">Utilization</div>
                      <div className="queue-rail-tile-value">{metrics.utilization}%</div>
                    </div>
                    <div className="queue-rail-tile">
                      <div className="queue-rail-tile-label">Active slots</div>
                      <div className="queue-rail-tile-value">
                        {metrics.activeCount}/{metrics.maxConcurrent}
                      </div>
                    </div>
                    <div className="queue-rail-tile">
                      <div className="queue-rail-tile-label">Queue depth</div>
                      <div className="queue-rail-tile-value">{metrics.queuedCount}</div>
                    </div>
                    {/* The fifth tile, and what keeps an absent band legible: 0
                        here is why "no band" reads as nothing waiting rather
                        than as an error or a missing feature. The label links to
                        /machine, which owns the lease. */}
                    <div className="queue-rail-tile">
                      <div className="queue-rail-tile-label">
                        <Link to={machinePath("capacity")}>Waiting for machine</Link>
                      </div>
                      <div className="queue-rail-tile-value">{metrics.waitingForMachine}</div>
                    </div>
                  </div>
                </>
              ) : null}

              {activeSidebarTab === "history" ? <QueueHistoryRail /> : null}

              {activeSidebarTab === "controls" && showControls ? (
                <>
                  <QueueLaneCount />
                  <div className="queue-rail-divider" />
                  <QueueGitAutomationList workspaces={workspaces} />
                  <div className="queue-rail-divider" />
                  <QueueAdvancedControls
                    activeRuns={activeRuns || []}
                    queuedRuns={queuedRuns || []}
                  />
                </>
              ) : null}

              {activeSidebarTab === "analytics" && showAnalytics ? (
                <QueueHistoricalAnalytics />
              ) : null}
            </div>

            <div className="queue-rail-baxter">
              <img src={baxterHead} alt="" width={32} height={32} />
              <div className="queue-rail-baxter-copy">{idleCopy}</div>
            </div>
          </div>
        </aside>
      </div>
    </div>
  );
}
