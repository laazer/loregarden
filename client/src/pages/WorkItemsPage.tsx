import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { api } from "../api/client";
import { DashboardActiveTickets } from "../components/DashboardActiveTickets";
import { PageTopbar } from "../components/TopbarPageSlot";
import { Button } from "../components/ui/Button";
import { Input } from "../components/ui/Input";
import { PaneSkeleton } from "../components/ui/PaneSkeleton";
import { WorkItemsFilterBar } from "../components/workItems/WorkItemsFilterBar";
import { WorkItemsTable } from "../components/workItems/WorkItemsTable";
import { pathForPage, ticketPath } from "../lib/appNavigation";
import { pendingApprovals } from "../lib/homeNeedsYou";
import { runningTickets } from "../lib/runningTickets";
import {
  DEFAULT_WORK_ITEMS_SORT,
  NO_WORK_ITEMS_FILTERS,
  WORK_ITEMS_VIEWS,
  activeFilterCount,
  flattenWorkItems,
  inView,
  matchesFilters,
  matchesSearch,
  parseWorkItemsFilters,
  parseWorkItemsView,
  sortWorkItems,
  viewCounts,
  workspaceOptions,
  type ShipNeed,
  type WorkItemsSort,
  type WorkItemsSortKey,
  type WorkItemsFilters,
  type WorkItemsView,
  writeWorkItemsFilters,
} from "../lib/workItemsTable";
import { useQueueStatus } from "../state/QueueStatusContext";
import { peekTicket } from "../state/ticketPeekStore";
import { describeError, pushToast } from "../state/toastStore";
import { useUiStore } from "../state/uiStore";
import { AllClear, LoadFailed, NoMatches, NothingYet } from "../components/garden/GardenState";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { StaleReadNotice } from "../components/ui/StaleReadNotice";
import "./WorkItemsPage.css";

/** Rows drawn at once; the rest are a click away, so 1,200 rows never mount together. */
const PAGE_SIZE = 200;

/** What an empty view says, and whether empty is the answer you want from it. */
const EMPTY_VIEW: Record<Exclude<WorkItemsView, "all">, { title: string; good: boolean }> = {
  needs_me: { title: "Nothing needs you", good: true },
  running: { title: "Nothing is running", good: false },
  in_flight: { title: "No ticket is in progress", good: false },
  blocked: { title: "No ticket is blocked", good: true },
  open: { title: "Every ticket is finished", good: true },
};

/**
 * Every work item, as a table, answering "which tickets need me now, and why?"
 * by default and "where is everything?" one tab over. The Console's tree is
 * for working one ticket; this page is for finding it among a thousand.
 */
export function WorkItemsPage() {
  const [params, setParams] = useSearchParams();
  const view = parseWorkItemsView(params.get("view"));
  const paramsKey = params.toString();
  // Keyed on the string, so a re-render with equal params keeps the same object.
  const filters = useMemo(() => parseWorkItemsFilters(new URLSearchParams(paramsKey)), [paramsKey]);
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<WorkItemsSort>(DEFAULT_WORK_ITEMS_SORT);
  // Only a click shows "Refreshing…"; the 15 s poll refetches quietly.
  const [refreshing, setRefreshing] = useState(false);
  // How many rows are drawn, for the filters it was chosen under: any change
  // of view, search, workspace or sort starts again at one page. Derived rather
  // than reset in an effect, which runs after the commit and could undo a
  // "Show more" clicked in between.
  const [paging, setPaging] = useState({ key: "", count: PAGE_SIZE });

  const tree = useQuery({
    // Drawn on the page: in the rows' place, or over the rows still held.
    meta: { suppressErrorToast: true },
    queryKey: ["ticket-tree", "work-items"],
    queryFn: () => api.ticketTree({}),
    refetchInterval: 15_000,
  });

  const failure = usePolledReadFailure(tree, "work-items", Boolean(tree.data?.length));

  // What each awaiting ticket is asked, for the "Needs me" view's reason
  // column. The inbox's own query, polled app-wide by the topbar, so this
  // view never disagrees with the inbox.
  const approvalsQ = useQuery({
    // One `meta` per query key, last observer to set options winning: every
    // observer of ["approvals"] has to name the same thing as having failed.
    meta: { errorTitle: "Load approvals" },
    queryKey: ["approvals"],
    queryFn: () => api.approvals(),
    enabled: view === "needs_me",
  });
  useEffect(() => {
    if (approvalsQ.isError) {
      pushToast({
        tone: "error",
        title: "Approvals did not load",
        message: `${describeError(approvalsQ.error)}. The reason column says only that a ticket awaits you until they do.`,
      });
    }
  }, [approvalsQ.isError, approvalsQ.error]);
  const shipsQ = useQuery({
    // The effect below names what is missing; the global toast would only repeat it.
    meta: { suppressErrorToast: true },
    queryKey: ["done-ticket-ship", "all"],
    queryFn: () => api.doneTicketShip(),
    refetchInterval: 15_000,
    placeholderData: (previous) => previous,
  });
  const unavailableProbe = shipsQ.data?.probes.find((probe) => probe.listing_state === "unavailable");
  const shipsUnavailableMessage = shipsQ.isError
    ? describeError(shipsQ.error)
    : unavailableProbe
      ? describeError(unavailableProbe.error, "request failed")
      : null;
  useEffect(() => {
    if (shipsUnavailableMessage === null) return;
    pushToast({
      tone: "error",
      title: "Ships did not load",
      message: shipsUnavailableMessage,
    });
  }, [shipsUnavailableMessage]);
  const approvalsByTicket = useMemo(() => {
    const byTicket = new Map<string, NonNullable<typeof approvalsQ.data>[number]>();
    for (const approval of pendingApprovals(approvalsQ.data)) {
      if (!byTicket.has(approval.ticket_id)) byTicket.set(approval.ticket_id, approval);
    }
    return byTicket;
  }, [approvalsQ.data]);
  const shipsByTicket = useMemo(() => {
    const byTicket = new Map<string, ShipNeed>();
    for (const probe of shipsQ.data?.probes ?? []) {
      for (const violation of probe.violations) {
        byTicket.set(violation.ticket_id, {
          reason: violation.reason,
          pr_number: violation.pr_number,
          pr_url: violation.pr_url,
        });
      }
    }
    return byTicket;
  }, [shipsQ.data]);
  const shipsIncomplete = (shipsQ.data?.probes ?? []).some((probe) => probe.listing_state === "incomplete");
  const navigate = useNavigate();
  const setInboxOpen = useUiStore((s) => s.setInboxOpen);

  const { activeRuns } = useQueueStatus();
  const runs = useMemo(() => new Map(runningTickets(activeRuns).map((run) => [run.ticket_id, run])), [activeRuns]);
  const runningIds = useMemo(() => new Set(runs.keys()), [runs]);

  const all = useMemo(() => flattenWorkItems(tree.data ?? []), [tree.data]);
  const workspace = filters.workspace;
  const inWorkspace = useMemo(
    () => (workspace === "all" ? all : all.filter((row) => row.node.workspace_slug === workspace)),
    [all, workspace],
  );
  const counts = useMemo(
    () => viewCounts(inWorkspace, runningIds, shipsByTicket),
    [inWorkspace, runningIds, shipsByTicket],
  );
  const inViewRows = useMemo(
    () => inWorkspace.filter((row) => inView(view, row.node, runningIds, shipsByTicket)),
    [inWorkspace, view, runningIds, shipsByTicket],
  );
  const rows = useMemo(
    () => sortWorkItems(inViewRows.filter((row) => matchesFilters(row, filters) && matchesSearch(row, search)), sort),
    [inViewRows, filters, search, sort],
  );

  const pageKey = `${view}|${search}|${paramsKey}|${sort.key}|${sort.dir}`;
  const shown = paging.key === pageKey ? paging.count : PAGE_SIZE;

  const setView = (next: WorkItemsView) =>
    setParams((prev) => {
      const out = new URLSearchParams(prev);
      if (next === "needs_me") out.delete("view");
      else out.set("view", next);
      return out;
    });

  const setFilters = (next: WorkItemsFilters) =>
    setParams((prev) => writeWorkItemsFilters(prev, next), { replace: true });

  const toggleSort = (key: WorkItemsSortKey) =>
    setSort((prev) =>
      prev.key === key
        ? { key, dir: prev.dir === "ascending" ? "descending" : "ascending" }
        : { key, dir: "ascending" },
    );

  const filterCount = activeFilterCount(filters);
  const filtering = search.trim() !== "" || filterCount > 0;
  const clearAll = () => {
    setSearch("");
    setFilters(NO_WORK_ITEMS_FILTERS);
  };

  return (
    <div className="screen-view wi-page">
      <PageTopbar title="Work items">
        <span className="topbar-page-note">Every ticket across workspaces; open one in the Console</span>
      </PageTopbar>

      <DashboardActiveTickets onSelect={(ticketId) => peekTicket(ticketId)} />

      <div className="wi-toolbar">
        <div className="wi-views" role="group" aria-label="Which work items">
          {WORK_ITEMS_VIEWS.map(({ key, label }) => (
            <Button
              key={key}
              variant="plain"
              className={`wi-view${view === key ? " wi-view--active" : ""}`}
              aria-pressed={view === key}
              onClick={() => setView(key)}
            >
              {label}
              <span className="count-pill">{tree.data ? counts[key] : "…"}</span>
            </Button>
          ))}
        </div>
        <Input
          type="search"
          className="wi-search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Search title, id or parent"
          aria-label="Search work items"
        />
        <span className="wi-count" aria-live="polite">
          {tree.data
            ? `${rows.length} ticket${rows.length === 1 ? "" : "s"}${shipsIncomplete ? " · ships incomplete" : ""}`
            : ""}
        </span>
        <Button
          variant="secondary"
          compact
          disabled={refreshing || tree.isPending}
          onClick={() => {
            setRefreshing(true);
            // refetch() resolves with the error in its result rather than
            // rejecting; the page draws it.
            void tree.refetch().finally(() => setRefreshing(false));
          }}
          title="Reload the ticket tree now (it also refreshes every 15 s)"
        >
          {refreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </div>
      <div className="wi-toolbar wi-toolbar--filters">
        <WorkItemsFilterBar
          filters={filters}
          onChange={setFilters}
          rows={inViewRows}
          workspaces={workspaceOptions(all)}
          totalCount={all.length}
        />
        {filtering ? (
          <Button variant="plain" compact className="wi-clear" onClick={clearAll}>
            Clear filters{filterCount > 0 ? ` (${filterCount})` : ""}
          </Button>
        ) : null}
      </div>

      <div className="wi-body">
        {failure.stale ? (
          <StaleReadNotice
            lead="These work items may be out of date: the last refresh failed."
            error={failure.stale.error}
            fallback="The server did not answer."
          />
        ) : null}
        {failure.blocking ? (
          <LoadFailed what="Work items" error={failure.blocking.error} onRetry={tree.refetch} />
        ) : tree.isPending ? (
          <PaneSkeleton variant="list" rows={12} label="Loading work items…" />
        ) : rows.length === 0 ? (
          filtering ? (
            <NoMatches
              title={
                search.trim() ? `No work item here matches “${search.trim()}”` : "No work item here matches these filters"
              }
              clearLabel="Clear filters"
              onClear={clearAll}
            />
          ) : (
            <EmptyView view={view} openCount={counts.open} onShowOpen={() => setView("open")} />
          )
        ) : (
          <>
            <WorkItemsTable
              rows={rows.slice(0, shown)}
              runs={runs}
              sort={sort}
              onSort={toggleSort}
              showWhy={view === "needs_me"}
              approvals={approvalsByTicket}
              ships={shipsByTicket}
              onOpenApproval={(ticketId) => {
                setInboxOpen(true);
                navigate(ticketPath(ticketId));
              }}
            />
            {rows.length > shown ? (
              <div className="wi-more">
                <Button variant="secondary" compact onClick={() => setPaging({ key: pageKey, count: shown + PAGE_SIZE })}>
                  Show {Math.min(PAGE_SIZE, rows.length - shown)} more of {rows.length - shown} remaining
                </Button>
              </div>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}

function EmptyView({
  view,
  openCount,
  onShowOpen,
}: {
  view: WorkItemsView;
  openCount: number;
  onShowOpen: () => void;
}) {
  if (view === "all") {
    return (
      <NothingYet
        title="No work items yet"
        action={
          <Link className="btn-primary" to={pathForPage("dashboard")}>
            Create one in the Console
          </Link>
        }
      />
    );
  }
  const { title, good } = EMPTY_VIEW[view];
  const showOpen =
    view === "open" ? null : (
      <Button variant="secondary" onClick={onShowOpen}>
        Show open tickets ({openCount})
      </Button>
    );
  return good ? <AllClear title={title} onward={showOpen} /> : <NothingYet title={title} action={showOpen} />;
}
