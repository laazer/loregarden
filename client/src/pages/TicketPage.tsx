import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api, type WorkItemType } from "../api/client";
import { CopyValueButton } from "../components/CopyValueButton";
import { ArtifactPaneBody } from "../components/dashboard/ArtifactPaneBody";
import { ArtifactTabBar } from "../components/dashboard/ArtifactTabBar";
import { CreateWorkItemFlow, type CreateWorkItemRequest } from "../components/dashboard/CreateWorkItemFlow";
import { WorkflowRunControls } from "../components/dashboard/WorkflowRunControls";
import { DashboardTicketDetailsButton } from "../components/DashboardTicketDetailsButton";
import { PriorityTag } from "../components/PriorityTag";
import { TicketGithubSyncButton } from "../components/TicketGithubSyncButton";
import { TicketFailurePanel } from "../components/ticket/TicketFailurePanel";
import { TicketPartOf } from "../components/ticket/TicketPartOf";
import { TicketMergeQueueStrip } from "../components/mergeQueue/TicketMergeQueueStrip";
import { TicketSplitLine } from "../components/ticket/TicketSplitLine";
import { TicketChatView } from "../components/ticket/TicketChatView";
import { TicketWorkflowColumn } from "../components/ticket/TicketWorkflowColumn";
import { TicketWorkModals } from "../components/ticket/TicketWorkModals";
import { Button } from "../components/ui/Button";
import { WorkflowPaneTicketMeta } from "../components/WorkflowPaneTicketMeta";
import { useTicketWork } from "../hooks/useTicketWork";
import { type ArtifactTab, canonicalArtifactTab, isArtifactTab, ticketPath } from "../lib/appNavigation";
import {
  DEFAULT_ARTIFACT_TAB,
  navigateToTicket,
  navigateToTicketTab,
  useArtifactTabFromRoute,
  useTicketIdFromRoute,
} from "../lib/useAppNavigation";
import { findTicketTreeNode } from "../lib/parentTicketTree";
import { hasParts, partsProgress } from "../lib/ticketParts";
import { canHaveChildren } from "../lib/workItemHierarchy";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { useUiStore } from "../state/uiStore";
import { describeError } from "../state/toastStore";
import { Gone } from "../components/garden/GardenState";

import "./TicketPage.css";

/**
 * The page's views. Ticket holds the reading tabs; Chat is Baxter's thread with
 * the ticket's cards beside it; Diff fills the page.
 *
 * The Hive view went with `lg-hive-workplace-900`: the office floor it filled
 * the page with is machine-wide now and lives at `/machine/floor`, and the
 * half that was genuinely per-ticket — the agent map of this ticket's own tool
 * calls — is a reading tab beside the others.
 */
type TicketView = "ticket" | "chat" | "diff";

const VIEW_LABELS: Record<TicketView, string> = { ticket: "Ticket", chat: "Chat", diff: "Diff" };
const VIEWS: readonly TicketView[] = ["ticket", "chat", "diff"];
const READING_TABS: readonly ArtifactTab[] = ["timeline", "outputs", "pr", "approvals"];
const MORE_READING_TABS: readonly ArtifactTab[] = ["agents", "monitor"];

function viewForTab(tab: ArtifactTab): TicketView {
  if (tab === "chat") return "chat";
  if (tab === "diff") return "diff";
  return "ticket";
}

/** Below this the workflow, the outputs and Baxter cannot sit side by side; he docks at the bottom. */
const GUIDE_NARROW = "(max-width: 1280px)";

type SubTicketParent = { id: string; title: string; work_item_type: WorkItemType; workspace_slug?: string };

/**
 * One ticket, full width: where it sits and what it is at the top, its
 * workflow down the left, and what its runs produced in the main column. The
 * Console is where tickets are browsed; this is where one is worked.
 */
export function TicketPage() {
  const ticketId = useTicketIdFromRoute();
  const { artifactTab: rawArtifactTab } = useParams<{ artifactTab?: string }>();
  const artifactTab = useArtifactTabFromRoute();
  const view = viewForTab(artifactTab);
  const work = useTicketWork(ticketId);
  const { sel } = work;
  const { expandedTicketIds, toggleExpanded, openEditorFile } = useUiStore();
  const expandedSet = useMemo(() => new Set(expandedTicketIds), [expandedTicketIds]);
  const [createRequest, setCreateRequest] = useState<CreateWorkItemRequest | null>(null);
  // The reading tab to return to from Diff.
  const [lastReadingTab, setLastReadingTab] = useState<ArtifactTab>(DEFAULT_ARTIFACT_TAB);

  useEffect(() => {
    if (view === "ticket") setLastReadingTab(artifactTab);
  }, [view, artifactTab]);

  // Baxter is the page's guide: on a wide window his conversation opens docked
  // on the right, the composer inside it, as on the initiative plan page.
  // Opened per ticket, so arriving at one shows its chat; the edge is the
  // screen's, so leaving gives the operator's own back.
  const narrow = useMediaQuery(GUIDE_NARROW);
  const setCopilotOpen = useUiStore((s) => s.setCopilotOpen);
  const setScreenDockEdge = useUiStore((s) => s.setScreenDockEdge);
  useEffect(() => {
    // The Chat view is that conversation, full width: the dock would be a second copy.
    if (!narrow && ticketId && view !== "chat") setCopilotOpen(true);
  }, [narrow, ticketId, view, setCopilotOpen]);
  useEffect(() => {
    if (narrow) return undefined;
    setScreenDockEdge("right");
    return () => setScreenDockEdge(null);
  }, [narrow, setScreenDockEdge]);

  useEffect(() => {
    if (!ticketId || !rawArtifactTab || isArtifactTab(rawArtifactTab)) return;
    // A retired tab (/logs, /errors, /artifacts…) lands on the view that holds it now.
    navigateToTicket(ticketId, { tab: canonicalArtifactTab(rawArtifactTab) ?? DEFAULT_ARTIFACT_TAB, replace: true });
  }, [ticketId, rawArtifactTab]);

  const parentId = sel?.parent_ticket_id ?? null;
  const parent = useQuery({
    queryKey: ["ticket", parentId],
    queryFn: () => api.ticket(parentId!),
    enabled: Boolean(parentId),
  });

  const openTicket = (id: string) => navigateToTicket(id, { tab: lastReadingTab });

  // A split ticket's forward action is its parts': open the one running, or
  // run them. Its own stages stopped at the split.
  const showsParts = Boolean(sel && hasParts(sel) && sel.child_count > 0);
  const progress = partsProgress(work.children);
  const partsAction = !showsParts
    ? undefined
    : progress.running && progress.current
      ? { label: "Open running part", onClick: () => openTicket(progress.current!.id) }
      : progress.current
        ? { label: work.orchestrate.isPending ? "Starting…" : "Run parts", onClick: () => work.setAssembleModalOpen(true) }
        : undefined;
  const parentShowsParts = Boolean(parent.data && hasParts(parent.data));
  const siblings = parentShowsParts && parentId ? (findTicketTreeNode(work.workspaceTree, parentId)?.children ?? []) : [];

  const openCreateSubTicket = (target: SubTicketParent) => {
    if (!canHaveChildren(target.work_item_type)) return;
    const slug = target.workspace_slug || work.activeWorkspaceSlug;
    if (!slug) return;
    setCreateRequest({ workspaceSlug: slug, parent: { id: target.id, title: target.title, type: target.work_item_type } });
  };

  const goToView = (next: TicketView) => {
    if (!ticketId) return;
    navigateToTicketTab(ticketId, next === "ticket" ? lastReadingTab : next);
  };

  if (!sel) {
    return (
      <div className="screen-view ticket-page">
        <TicketPageFallback loading={work.detail.isPending} error={work.detail.error} onRetry={() => void work.detail.refetch()} />
      </div>
    );
  }

  return (
    // On Chat the thread needs the height: the title takes one line, and what
    // the header's strips say is in the cards beside it.
    <div className={`screen-view ticket-page${view === "chat" ? " ticket-page--chat" : ""}`}>
      <header className="ticket-page-header">
        <nav className="ticket-page-crumbs" aria-label="Breadcrumb">
          <ol>
            <li>
              <Link to="/console">Console</Link>
            </li>
            {parentId ? (
              <li>
                <Link to={ticketPath(parentId, lastReadingTab)} className="ticket-page-crumb-parent">
                  {parent.data?.title ?? parent.data?.external_id ?? "Parent"}
                </Link>
              </li>
            ) : null}
            <li aria-current="page">
              <CopyValueButton value={sel.external_id} what={`ticket id ${sel.external_id}`} className="ticket-page-id">
                {sel.external_id}
              </CopyValueButton>
            </li>
          </ol>
        </nav>

        <div className="ticket-page-views" role="tablist" aria-label="Ticket page views">
          {VIEWS.map((v) => (
            <Button
              key={v}
              variant="plain"
              role="tab"
              aria-selected={view === v}
              className={`ticket-page-view${view === v ? " is-active" : ""}`}
              onClick={() => goToView(v)}
            >
              {VIEW_LABELS[v]}
            </Button>
          ))}
        </div>

        <div className="ticket-page-title-row">
          <PriorityTag priority={sel.priority} className="prio--md" />
          <h1 className="ticket-page-title" title={view === "chat" ? sel.title : undefined}>
            {sel.title}
          </h1>
          <div className="ticket-page-actions">
            <TicketGithubSyncButton ticketId={sel.id} />
            <DashboardTicketDetailsButton ticketId={sel.id} />
            <WorkflowRunControls
              placement="header"
              ticket={sel}
              workflowTemplates={work.workflowTemplates.data}
              hasActiveRun={work.hasActiveRun}
              workflowBusy={work.workflowBusy}
              startRunPending={work.startRun.isPending}
              assemblePending={work.orchestrate.isPending && work.orchestrate.variables?.ticketId === sel.id}
              pausePending={work.stopTicket.isPending}
              isStageRunning={work.isStageRunning}
              onAssemble={() => work.setAssembleModalOpen(true)}
              onPause={() => work.stopTicket.mutate()}
              onRerun={work.setRunConfirmStageKey}
              onDelete={() => work.setDeleteTicketTarget(sel)}
              onEditState={() => work.setStateModalOpen(true)}
              partsAction={partsAction}
            />
          </div>
        </div>
        <WorkflowPaneTicketMeta
          ticket={sel}
          hasRunErrors={work.hasRunErrors}
          failureShown={view === "ticket"}
          onAddChild={openCreateSubTicket}
        />
        {showsParts ? (
          <TicketSplitLine
            ticket={sel}
            parts={work.children}
            loading={work.treeLoading}
            error={work.treeError}
            onRetry={work.refetchTree}
          />
        ) : null}
        {parent.data && siblings.length > 0 ? (
          <TicketPartOf ticketId={sel.id} parent={parent.data} siblings={siblings} tab={lastReadingTab} />
        ) : null}
        {view === "chat" ? null : <TicketMergeQueueStrip ticketId={sel.id} />}
      </header>

      {view === "chat" ? (
        <div className="ticket-page-body">
          <TicketChatView
            ticket={sel}
            work={work}
            expandedIds={expandedSet}
            onOpenTicket={openTicket}
            onToggleChild={toggleExpanded}
            onAddChild={openCreateSubTicket}
          />
        </div>
      ) : (
      <div className="ticket-page-body">
        {view === "ticket" ? (
          <aside className="ticket-page-workflow" aria-label="Workflow">
            <TicketWorkflowColumn
              ticket={sel}
              work={work}
              expandedIds={expandedSet}
              onOpenTicket={openTicket}
              onToggleChild={toggleExpanded}
              onAddChild={openCreateSubTicket}
            />
          </aside>
        ) : null}
        <section className="ticket-page-main" aria-label={VIEW_LABELS[view]}>
          {view === "ticket" ? (
            <TicketFailurePanel
              ticket={sel}
              runs={work.ticketRuns.data ?? []}
              isActive={work.hasActiveRun || sel.workflow_stage_status === "running"}
              onOpenRunLog={work.setLogRunId}
            />
          ) : null}
          {view === "ticket" ? (
            <div className="tab-bar">
              <ArtifactTabBar
                artifactTab={artifactTab}
                selectedId={sel.id}
                hasRunErrors={work.hasRunErrors}
                outputCount={work.artifactsFeed.data?.items.filter((item) => !item.system).length ?? 0}
                approvalCount={work.pendingApprovalCount}
                hasPr={!!sel.artifacts?.pr}
                primaryTabs={READING_TABS}
                moreTabs={MORE_READING_TABS}
              />
            </div>
          ) : null}
          <div className="artifact-tab-body">
            <ArtifactPaneBody
              artifactTab={artifactTab}
              ticket={sel}
              hasActiveRun={work.hasActiveRun}
              pendingApprovals={work.pendingApprovalCount}
              childTickets={work.children}
              selectedId={sel.id}
              activeWorkspaceSlug={work.activeWorkspaceSlug}
              isOpeningPr={work.openPr.isPending}
              isCommittingPush={work.commitPush.isPending}
              onOpenRunLog={work.setLogRunId}
              onOpenTicket={openTicket}
              onOpenEditorFile={openEditorFile}
              onOpenPr={() => work.openPr.mutate(sel.id)}
              onCommitPush={() => work.commitPush.mutate(sel.id)}
            />
          </div>
        </section>
      </div>
      )}

      <TicketWorkModals work={work} />

      {createRequest && (
        <CreateWorkItemFlow
          request={createRequest}
          workspaceIsAll={false}
          workspaces={work.activeWorkspaces}
          selectedTicketId={sel.id}
          ticketTree={work.workspaceTree}
          onCreated={(ticket) => navigateToTicket(ticket.id, { replace: true })}
          onClose={() => setCreateRequest(null)}
        />
      )}
    </div>
  );
}

/** What stands in for the page before the ticket arrives, or when it cannot. */
function TicketPageFallback({
  loading,
  error,
  onRetry,
}: {
  loading: boolean;
  error: Error | null;
  onRetry: () => void;
}) {
  if (error) {
    return (
      <div className="ticket-page-fallback" role="alert">
        <p>This ticket could not be loaded: {describeError(error)}. Try again, or go back and pick it from the Console.</p>
        <div className="ticket-page-fallback-actions">
          <Button variant="primary" onClick={onRetry}>
            Try again
          </Button>
          <Link to="/console">Back to the Console</Link>
        </div>
      </div>
    );
  }
  if (loading) {
    return (
      <div className="ticket-page-skeleton" aria-busy="true" aria-label="Loading ticket">
        <div className="ticket-page-skeleton-line ticket-page-skeleton-line--short" />
        <div className="ticket-page-skeleton-line ticket-page-skeleton-line--title" />
        <div className="ticket-page-skeleton-line" />
      </div>
    );
  }
  return (
    <Gone
      title="No ticket here"
      wayBack={
        <Link className="btn-secondary" to="/console">
          Open the Console
        </Link>
      }
    />
  );
}
