import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api/client";
import {
  METRICS_WINDOWS,
  workspaceMetricsApi,
  workspaceMetricsKeys,
  type MetricsWindow,
  type TimingSeries,
} from "../api/workspaceMetricsApi";
import { PageTopbar } from "../components/TopbarPageSlot";
import { Button } from "../components/ui/Button";
import { Select } from "../components/ui/Select";
import { DashboardSection } from "../components/workspaceDashboard/DashboardSection";
import { SlowestFilesTable } from "../components/workspaceMetrics/SlowestFilesTable";
import { TimingTrend } from "../components/workspaceMetrics/TimingTrend";
import { workspaceDashboardPath } from "../lib/appNavigation";
import { duration } from "../lib/duration";
import { changeTone, medianChange } from "../lib/workspaceMetrics";
import { AllClear, NothingYet } from "../components/garden/GardenState";
import "./WorkspaceDashboardPage.css";
import "./WorkspaceMetricsPage.css";

interface WorkspaceMetricsPageProps {
  workspaceSlug: string;
}

/**
 * "Is this workspace's test suite getting slower, and where?"
 *
 * CI time per landing first (CI's full suite as a landing waits on it),
 * then pre-push time, each a daily median with the last week beside the one
 * before; then the test files that grew, which is where the operator goes
 * next. One read, so the sections load and fail together.
 */
export function WorkspaceMetricsPage({ workspaceSlug }: WorkspaceMetricsPageProps) {
  const [days, setDays] = useState<MetricsWindow>(30);
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.workspaces });
  const name = workspaces.data?.find((ws) => ws.slug === workspaceSlug)?.name ?? workspaceSlug;
  const query = useQuery({
    queryKey: workspaceMetricsKeys.metrics(workspaceSlug, days),
    queryFn: () => workspaceMetricsApi.metrics(workspaceSlug, days),
    // The previous window stays on screen, marked as updating, while the next loads.
    placeholderData: (previous) => previous,
  });
  const data = query.data;
  const updating = query.isFetching && !query.isPending;

  return (
    <div className="screen-view screen-view--workspace-dashboard">
      <PageTopbar title={`${name} test times`}>
        <Link to={workspaceDashboardPath(workspaceSlug)} className="topbar-page-note">
          {name} dashboard
        </Link>
        <label className="wsm-window">
          <span>Window</span>
          <Select
            aria-label="Window"
            value={String(days)}
            onChange={(event) => setDays(Number(event.target.value) as MetricsWindow)}
            disabled={query.isPending}
          >
            {METRICS_WINDOWS.map((option) => (
              <option key={option} value={option}>
                Last {option} days
              </option>
            ))}
          </Select>
        </label>
        <Button
          variant="secondary"
          className="topbar-page-btn"
          disabled={query.isFetching}
          aria-busy={query.isFetching}
          onClick={() => void query.refetch()}
        >
          {query.isFetching ? "Refreshing…" : "Refresh"}
        </Button>
      </PageTopbar>

      <div className="wsd-body" aria-busy={updating}>
        {updating ? (
          <p className="wsd-note" role="status">
            Updating…
          </p>
        ) : null}

        <DashboardSection
          id="wsm-queue"
          title="CI time per landing"
          count={data ? latestMedian(data.merge_queue) : undefined}
          queries={[query]}
          what="CI times"
          subject={String(days)}
          empty={(data?.merge_queue.days.length ?? 0) === 0}
          emptyState={
            <NothingYet line title={`Nothing went through the merge queue in the last ${days} days`} action={null} />
          }
          skeletonRows={3}
        >
          {data ? (
            <>
              <SeriesHeadline series={data.merge_queue} compareDays={data.compare_days} what="queue entries" failedWhat="did not land" />
              <TimingTrend
                label="CI time per landing"
                days={data.merge_queue.days}
                runsLabel="Entries ended"
                failedLabel="Not landed"
              />
            </>
          ) : null}
        </DashboardSection>

        <DashboardSection
          id="wsm-push"
          title="Test time per push"
          count={data && data.pre_push.source === "ok" ? latestMedian(data.pre_push) : undefined}
          queries={[query]}
          what="Push times"
          subject={String(days)}
          empty={data?.pre_push.source === "missing" || (data?.pre_push.days.length ?? 0) === 0}
          emptyState={
            <NothingYet
              line
              title={
                data?.pre_push.source === "missing"
                  ? data.pre_push.detail
                  : `No push ran tests in the last ${days} days`
              }
              action={null}
            />
          }
          skeletonRows={3}
        >
          {data && data.pre_push.source === "unreadable" ? (
            <p className="wsd-section-error" role="alert">
              Could not read the push run log: {data.pre_push.detail}
            </p>
          ) : null}
          {data && data.pre_push.source === "ok" ? (
            <>
              <SeriesHeadline series={data.pre_push} compareDays={data.compare_days} what="pushes" failedWhat="failed" />
              {data.pre_push.detail ? <p className="wsd-note">{data.pre_push.detail}</p> : null}
              <TimingTrend
                label="Test time per push"
                days={data.pre_push.days}
                budgetSeconds={data.push_budget_seconds}
                runsLabel="Pushes"
                failedLabel="Failed"
                showTests
              />
            </>
          ) : null}
        </DashboardSection>

        <DashboardSection
          id="wsm-files"
          title="Slowest test files"
          count={data && data.slowest_files.length > 0 ? `from ${data.file_timed_runs} ${data.file_timed_runs === 1 ? "push" : "pushes"}` : undefined}
          queries={[query]}
          what="Slowest test files"
          subject={String(days)}
          empty={(data?.slowest_files.length ?? 0) === 0}
          emptyState={
            data?.file_timed_runs === 0 ? (
              <NothingYet line title={`No push timed its test files in the last ${days} days`} action={null} />
            ) : (
              <AllClear line title="No test file took over half a second" />
            )
          }
          skeletonRows={5}
        >
          {data ? (
            <SlowestFilesTable rows={data.slowest_files} compareDays={data.compare_days} />
          ) : null}
        </DashboardSection>
      </div>
    </div>
  );
}

function latestMedian(series: TimingSeries): string | undefined {
  return series.recent_median_seconds === null ? undefined : `${duration(series.recent_median_seconds)} median`;
}

interface SeriesHeadlineProps {
  series: TimingSeries;
  compareDays: number;
  what: string;
  failedWhat: string;
}

/** The answer in one line: the recent median, how it moved, and how many runs it rests on. */
function SeriesHeadline({ series, compareDays, what, failedWhat }: SeriesHeadlineProps) {
  const change = medianChange(series.recent_median_seconds, series.previous_median_seconds);
  const tone = changeTone(series.recent_median_seconds, series.previous_median_seconds);
  return (
    <p className="wsd-headline">
      {series.recent_median_seconds === null ? (
        <>No timed run in the last {compareDays} days.</>
      ) : (
        <>
          Median <strong>{duration(series.recent_median_seconds)}</strong> over the last {compareDays} days
          {change !== null ? (
            <>
              , <span className={`wsm-change wsm-change--${tone}`}>{change}</span> on the {compareDays} before (
              {duration(series.previous_median_seconds)})
            </>
          ) : (
            <>, with nothing in the {compareDays} days before to compare</>
          )}
          .
        </>
      )}{" "}
      <span className="wsd-muted">
        {series.runs} {what} in this window, {series.failed} {failedWhat}.
      </span>
    </p>
  );
}
