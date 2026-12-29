/**
 * The operator's plan review surface: a chat's `ticket_plan` card, and Ticket
 * Studio until it is removed.
 *
 * It answers one question: across the workspaces in play, is every item in this
 * draft in the right workspace, waiting on the right things, and is anything
 * unresolvable before I create it? Six fields over hundreds of rows is a table
 * (ux_surfaces_v1 §3), so it is a real `<table>` grouped one `<tbody>` per
 * workspace, and the card list it replaces would trip `findUsabilityProblems`'
 * `tabular-list` at this volume.
 *
 * The one signature move is the unresolvable-edge marker. A dependency or
 * relation target that resolves to neither a draft ref nor an existing ticket
 * gets a red `StatusChip` on the OFFENDING CELL — not on the row, because an
 * item carrying more than three edges needs to be told which one. While any
 * marker is on screen the commit is disabled and its `title` names the count.
 *
 * Everything the surface works out — resolvability, grouping, the filter
 * facets, the verbatim copy — is in `lib/ticketPlanReview.ts`; this file is
 * layout, state and the five states.
 *
 * Motion: there is none on the table, deliberately. No row stagger and no
 * entrance; commit progress is text rather than a bar, because a half-commit's
 * recovery needs the item number and a percentage cannot give it.
 */

import { useEffect, useId, useMemo, useState } from "react";

import { PaneSkeleton } from "../../ui/PaneSkeleton";
import { StaleReadNotice } from "../../ui/StaleReadNotice";
import { StatusChip } from "../../ui/StatusChip";
import { DocumentFreshnessChip } from "../../ui/DocumentFreshnessChip";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { Select } from "../../ui/Select";
import { describeError, pushToast } from "../../../state/toastStore";
import { workItemTypeLabel } from "../../../lib/workItemHierarchy";
import {
  ALL,
  DEFAULT_SORT,
  EMPTY_DRAFT_COPY,
  NO_FILTERS,
  commitLabel,
  countBy,
  edgeCell,
  groupRows,
  halfCommitCopy,
  inFlightCopy,
  inFlightLabel,
  noMatchCopy,
  overCapMark,
  planReviewRows,
  rowIsUnresolvable,
  rowsForFacet,
  unresolvableEdgeCount,
  workspaceLabel,
  type PlanReviewFilters,
  type PlanReviewRow,
  type PlanSort,
  type PlanSortKey,
} from "../../../lib/ticketPlanReview";

import type {
  TicketPlanCommitLedger,
  TicketPlanDraftItem,
  TicketPlanDocument,
} from "../../../api/types";

import "./TicketPlanReview.css";

/**
 * Where the commit is: nothing started, running, stopped part-way, or finished.
 *
 * `done` is a committed session — the rows are history, so the table is
 * read-only and no create button is offered, which is also what stops a second
 * commit of a plan that already landed.
 */
export type PlanCommitState = "idle" | "pending" | "error" | "done";

export interface TicketPlanReviewProps {
  /** The draft, in the session's own parent-first order. */
  items: TicketPlanDraftItem[];
  /** The approved document index, rendered as the second table. */
  documents: TicketPlanDocument[];
  /** The workspaces in play, for the grouping and the filter facet. */
  planWorkspaces: string[];
  commitState: PlanCommitState;
  /** Read from the session WHILE a commit runs; null before one starts. */
  ledger: TicketPlanCommitLedger | null;
  /** True while the draft read is in flight. */
  isLoading?: boolean;
  /** A failed draft read, or a failed or interrupted commit. */
  error?: unknown;
  onToggleInclude: (ref: string, include: boolean) => void;
  onOpenItem: (ref: string) => void;
  onCommit: () => void;
  /** Offered only after a commit stopped part-way. */
  onResume?: () => void;
  /** The empty state's one live control; without it the empty state is copy alone. */
  onScope?: () => void;
  /** What the empty state says; the scoping sentence by default. */
  emptyCopy?: string;
  /** The filtered-to-nothing state's one live control. */
  onClearFilters?: () => void;
  /**
   * Why the commit is refused before it is sent, for a reason this surface
   * cannot see: unsaved draft edits, or a draft over the acceptance-criteria
   * cap. The unresolvable-edge count still wins when there is one, because
   * `UI-ACTION` fixes that title.
   */
  commitBlockedReason?: string;
  /**
   * The session's own workspace. An item carrying no `workspace_slug` of its own
   * is created there (`item.workspace_slug or workspace.slug`), so it is what the
   * footer counts for such a row — without it a legacy single-workspace draft
   * offers `Create 2 items across 0 workspaces`, which names nowhere.
   * An `initiative` is created in no workspace and never counts.
   */
  sessionWorkspace?: string;
  /**
   * Replaces the `Create <N> items across <M> workspaces` label when the footer
   * carries a different action — a preview session finalizes an import, which
   * opens a confirmation rather than committing a plan.
   */
  commitActionLabel?: string;
}

/** The columns, in the order UI-QUESTION fixes them. */
const SORT_LABEL: Record<PlanSortKey, string> = {
  // The Ref column carries the default order: workspace, then the draft's own
  // parent-first order. Its control is named for what it sorts BY rather than
  // for the column it sits in, because the plan has no workspace column — the
  // workspace is the group header, and the six columns are fixed.
  workspace: "Sort by workspace",
  type: "Sort by type",
  title: "Sort by title",
};

function EdgeCell({ refs, unresolved }: { refs: string[]; unresolved: string[] }) {
  if (refs.length === 0) return null;
  const { shown, more } = edgeCell(refs);
  return (
    <>
      <span className="plan-review-edges">
        {shown.join(", ")}
        {more > 0 ? ` +${more} more` : ""}
      </span>
      {unresolved.length > 0 && (
        <StatusChip
          tone="bad"
          label="Unresolvable"
          title={`${unresolved.join(", ")} names neither a draft ref nor an existing ticket`}
        />
      )}
    </>
  );
}

function PlanRow({
  row,
  readOnly,
  onToggleInclude,
  onOpenItem,
}: {
  row: PlanReviewRow;
  readOnly: boolean;
  onToggleInclude: TicketPlanReviewProps["onToggleInclude"];
  onOpenItem: TicketPlanReviewProps["onOpenItem"];
}) {
  const { item } = row;
  return (
    <tr data-ref={item.ref} className="plan-review-row">
      <td className="plan-review-include">
        <Input
          type="checkbox"
          checked={item.selected}
          disabled={readOnly}
          aria-label={`Include ${item.title}`}
          onChange={(event) => onToggleInclude(item.ref, event.target.checked)}
        />
      </td>
      <td className="plan-review-type">{workItemTypeLabel(item.work_item_type)}</td>
      <td className="plan-review-ref">{item.ref}</td>
      {/*
        * No class of its own: the clamp belongs to the button inside it and the
        * cap mark to its own span, so a `plan-review-title` hook would name no
        * rule — which `classNamesResolve` refuses, rightly.
        */}
      <td>
        <Button
          variant="plain"
          className="plan-review-open"
          aria-label={`Open ${item.title}`}
          // The cell clamps the title to two lines, so the whole of it has to be
          // reachable without opening the row: the accessible name is fixed at
          // `Open <title>` by UI-STATE-KEYBOARD-AND-MOTION, and this is what a
          // pointer reads.
          title={item.title}
          disabled={readOnly}
          onClick={() => onOpenItem(item.ref)}
        >
          {item.title}
        </Button>
        {/*
          * The acceptance-criteria cap mark. It sits in this cell rather than a
          * seventh column because `UI-QUESTION` fixes the six, and outside the
          * button because the button's name is fixed at `Open <title>`.
          */}
        {overCapMark(item) && (
          <span className="plan-review-over-cap">{overCapMark(item)}</span>
        )}
      </td>
      <td className="plan-review-waits-for">
        <EdgeCell refs={item.depends_on} unresolved={row.unresolvedDependsOn} />
      </td>
      <td className="plan-review-relates-to">
        <EdgeCell refs={item.related_to} unresolved={row.unresolvedRelatedTo} />
      </td>
    </tr>
  );
}

function DocumentTable({
  documents,
  readOnly,
  onOpenItem,
}: {
  documents: TicketPlanDocument[];
  readOnly: boolean;
  onOpenItem: TicketPlanReviewProps["onOpenItem"];
}) {
  return (
    <table className="plan-review-table plan-review-doc-table">
      <thead>
        <tr>
          <th scope="col">Document</th>
          <th scope="col">Kind</th>
          <th scope="col">On ticket</th>
          <th scope="col">Summary</th>
        </tr>
      </thead>
      <tbody>
        {documents.map((document) => (
          <tr key={document.ref} className="plan-review-row">
            <td className="plan-review-doc-title">
              {document.title}
              {/* In the same cell as the title (lg-code-knowledge-1189 D2/AC12):
                  the third and last surface a person meets a document on. A
                  document still being planned has no artifact row, so the server
                  says nothing about it and the chip reads `Not anchored` — which
                  is true of it. */}
              <DocumentFreshnessChip freshness={document.freshness} />
            </td>
            <td className="plan-review-type">{document.kind}</td>
            <td className="plan-review-ref">
              <Button
                variant="plain"
                className="plan-review-open"
                aria-label={`Open ticket ${document.ticket_ref}`}
                disabled={readOnly}
                onClick={() => onOpenItem(document.ticket_ref)}
              >
                {document.ticket_ref}
              </Button>
            </td>
            <td className="plan-review-doc-summary">{document.summary}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function TicketPlanReview({
  items,
  documents,
  planWorkspaces,
  commitState,
  ledger,
  isLoading = false,
  error,
  onToggleInclude,
  onOpenItem,
  onCommit,
  onResume,
  onScope,
  emptyCopy = EMPTY_DRAFT_COPY,
  onClearFilters,
  commitBlockedReason,
  commitActionLabel,
  sessionWorkspace = "",
}: TicketPlanReviewProps) {
  const [filters, setFilters] = useState<PlanReviewFilters>(NO_FILTERS);
  const [sort, setSort] = useState<PlanSort>(DEFAULT_SORT);
  const workspaceId = useId();
  const typeId = useId();

  // The commit failed: report it once the way every other surface does, and
  // leave the persistent region below to say what a toast cannot — which item
  // it stopped at, and that resuming creates nothing twice.
  useEffect(() => {
    if (commitState !== "error") return;
    pushToast({
      tone: "error",
      title: describeError(error, "The plan could not be created"),
    });
  }, [commitState, error]);

  const rows = useMemo(() => planReviewRows(items), [items]);
  const visible = useMemo(() => rowsForFacet(rows, filters), [rows, filters]);
  const groups = useMemo(() => groupRows(visible, sort), [visible, sort]);

  const workspaceCounts = countBy(rowsForFacet(rows, filters, "workspace"), (row) => row.item.workspace_slug);
  const typeCounts = countBy(rowsForFacet(rows, filters, "type"), (row) => row.item.work_item_type);
  const unresolvableRows = rowsForFacet(rows, filters, "onlyUnresolvable").filter(rowIsUnresolvable).length;

  // Every plan workspace is offered whether or not the draft has reached it
  // yet, so a filter set while the rows are still on the wire applies when they
  // land. An item's own slug shows even when the plan does not register it.
  const workspaceOptions = Array.from(
    new Set([...planWorkspaces, ...rows.map((row) => row.item.workspace_slug)]),
  ).filter((slug) => slug !== "");
  const hasWorkspaceless = rows.some((row) => row.item.workspace_slug === "");

  const selected = rows.filter((row) => row.item.selected);
  const selectedWorkspaces = new Set(
    selected
      .filter((row) => row.item.work_item_type !== "initiative")
      .map((row) => row.item.workspace_slug || sessionWorkspace)
      .filter((slug) => slug !== ""),
  );
  const unresolvable = unresolvableEdgeCount(rows);

  const isCommitting = commitState === "pending";
  const readOnly = isCommitting || commitState === "done";
  const sortBy = (key: PlanSortKey) =>
    setSort((current) =>
      current.key === key
        ? { key, direction: current.direction === "asc" ? "desc" : "asc" }
        : { key, direction: "asc" },
    );
  const ariaSort = (key: PlanSortKey) =>
    sort.key !== key ? "none" : sort.direction === "asc" ? "ascending" : "descending";
  const sortHeader = (key: PlanSortKey, column: string) => (
    <th scope="col" aria-sort={ariaSort(key)} className={`plan-review-col-${key}`}>
      {/*
        * The control's name is its tooltip, and its own text is hidden from
        * assistive tech, so a screen reader hears what pressing it DOES
        * ("Sort by workspace") rather than the column it sits in — which the
        * `<th scope="col">` around it already announces. An `aria-label` here
        * would read as a second control named "Workspace" beside the filter
        * bar's workspace picker.
        */}
      <Button
        variant="plain"
        className="plan-review-sort"
        title={SORT_LABEL[key]}
        onClick={() => sortBy(key)}
      >
        <span aria-hidden="true">{column}</span>
        {sort.key === key && (
          <span aria-hidden="true">{sort.direction === "asc" ? "↑" : "↓"}</span>
        )}
      </Button>
    </th>
  );

  const clearFilters = () => {
    setFilters(NO_FILTERS);
    onClearFilters?.();
  };

  const showSkeleton = isLoading && items.length === 0;
  const showEmptyDraft = !showSkeleton && items.length === 0;
  const showNoMatch = !showSkeleton && items.length > 0 && visible.length === 0;

  return (
    <div className="plan-review">
      <div className="plan-review-filters" role="group" aria-label="Filter the draft plan">
        <span className="plan-review-filter-field">
          <label className="plan-review-filter-label" htmlFor={workspaceId}>
            Workspace
          </label>
          <Select
            id={workspaceId}
            className="btn-secondary filter-select"
            value={filters.workspace}
            onChange={(event) => setFilters({ ...filters, workspace: event.target.value })}
          >
            <option value={ALL}>All workspaces ({rows.length})</option>
            {workspaceOptions.map((slug) => (
              <option key={slug} value={slug}>
                {slug} ({workspaceCounts.get(slug) ?? 0})
              </option>
            ))}
            {hasWorkspaceless && (
              <option value="">No workspace ({workspaceCounts.get("") ?? 0})</option>
            )}
          </Select>
        </span>
        <span className="plan-review-filter-field">
          <label className="plan-review-filter-label" htmlFor={typeId}>
            Type
          </label>
          <Select
            id={typeId}
            className="btn-secondary filter-select"
            value={filters.type}
            onChange={(event) => setFilters({ ...filters, type: event.target.value })}
          >
            <option value={ALL}>All types ({rows.length})</option>
            {Array.from(typeCounts.keys()).map((type) => (
              <option key={type} value={type}>
                {workItemTypeLabel(type as TicketPlanDraftItem["work_item_type"])} (
                {typeCounts.get(type) ?? 0})
              </option>
            ))}
          </Select>
        </span>
        <label className="plan-review-filter-toggle">
          <Input
            type="checkbox"
            checked={filters.onlyUnresolvable}
            onChange={(event) => setFilters({ ...filters, onlyUnresolvable: event.target.checked })}
          />
          Only unresolvable ({unresolvableRows})
        </label>
      </div>

      {error != null && commitState !== "error" && (
        <StaleReadNotice
          lead="This draft plan may be out of date —"
          error={error}
          fallback="The draft could not be read."
          testId="plan-review-stale"
        />
      )}

      {isCommitting && (
        <p className="plan-review-progress" role="status">
          {inFlightCopy(ledger)}
        </p>
      )}

      {commitState === "error" && (
        <div className="plan-review-failure" data-testid="plan-commit-failure" role="alert">
          <p className="plan-review-failure-copy">{halfCommitCopy(ledger)}</p>
          {Object.keys(ledger?.items ?? {}).length > 0 && (
            <ul className="plan-review-created">
              {/*
                * Each created id is a link to the ticket it names. A browser
                * render of this region at 59 ids reported it as a dead-end
                * list — nothing to click in any of them — and the operator
                * reading a half-commit wants to see what landed, not just be
                * told it did. An `<a href>` rather than a router `Link`: the
                * surface is rendered outside a Router by its own tests, and a
                * whole-page load onto the ticket is what the operator wants
                * from here anyway.
                */}
              {Object.entries(ledger?.items ?? {}).map(([ref, externalId]) => (
                <li key={ref}>
                  <a href={`/tickets/${encodeURIComponent(externalId)}/timeline`}>{externalId}</a>
                </li>
              ))}
            </ul>
          )}
          {onResume && (
            <Button variant="secondary" onClick={onResume}>
              Resume commit
            </Button>
          )}
        </div>
      )}

      {showSkeleton && <PaneSkeleton variant="list" rows={8} label="Loading the draft plan…" />}

      {showEmptyDraft && (
        <div className="plan-review-empty">
          <p>{emptyCopy}</p>
          {onScope && (
            <Button variant="secondary" onClick={onScope}>
              Scope the brief
            </Button>
          )}
        </div>
      )}

      {showNoMatch && (
        <div className="plan-review-empty">
          <p>{noMatchCopy(items.length)}</p>
          <Button variant="secondary" onClick={clearFilters}>
            Clear filters
          </Button>
        </div>
      )}

      {!showSkeleton && !showEmptyDraft && !showNoMatch && (
        <div className="plan-review-table-wrap">
          <table className="plan-review-table">
            <thead>
              <tr>
                <th scope="col" className="plan-review-include">
                  Include
                </th>
                {sortHeader("type", "Type")}
                {sortHeader("workspace", "Ref")}
                {sortHeader("title", "Title")}
                <th scope="col" className="plan-review-waits-for-col">
                  Waits for
                </th>
                <th scope="col" className="plan-review-relates-to-col">
                  Relates to
                </th>
              </tr>
            </thead>
            {groups.map((group) => (
              <tbody key={group.slug || "no-workspace"}>
                <tr className="plan-review-group">
                  <td colSpan={6}>
                    <span className="plan-review-group-name">{workspaceLabel(group.slug)}</span>
                    <span className="plan-review-group-count">
                      {group.rows.length} {group.rows.length === 1 ? "item" : "items"}
                    </span>
                  </td>
                </tr>
                {group.rows.map((row) => (
                  <PlanRow
                    key={row.item.ref}
                    row={row}
                    readOnly={readOnly}
                    onToggleInclude={onToggleInclude}
                    onOpenItem={onOpenItem}
                  />
                ))}
              </tbody>
            ))}
          </table>
        </div>
      )}

      {documents.length > 0 && (
        <section className="plan-review-documents">
          <h3 className="plan-review-doc-heading">Planning documents</h3>
          <DocumentTable documents={documents} readOnly={readOnly} onOpenItem={onOpenItem} />
        </section>
      )}

      {/*
        * No Create button while a commit is stopped part-way AND a resume is
        * offered: the action there is `Resume commit` above, and offering both
        * reads as two ways to create the same plan. Where no resume is offered
        * the footer is the only way back, so it stays.
        */}
      <div className="plan-review-footer">
        {!(commitState === "error" && onResume) && commitState !== "done" && (
        <Button
          variant="primary"
          disabled={
            isCommitting ||
            unresolvable > 0 ||
            selected.length === 0 ||
            commitBlockedReason != null
          }
          title={
            unresolvable > 0
              ? `${unresolvable} edges in this draft resolve to nothing. Fix them before creating the plan.`
              : commitBlockedReason
          }
          onClick={onCommit}
        >
          {isCommitting
            ? inFlightLabel(ledger)
            : (commitActionLabel ?? commitLabel(selected.length, selectedWorkspaces.size))}
        </Button>
        )}
      </div>
    </div>
  );
}

