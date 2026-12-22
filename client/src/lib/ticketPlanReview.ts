/**
 * What the plan review surface has to work out before it can draw a row.
 *
 * Kept beside the component rather than inside it because every one of these is
 * a question with one right answer and no React in it: does this edge resolve,
 * which rows does the filter bar leave, which group does a row sit in, and what
 * does the commit button say. The surface itself is then layout and state.
 *
 * The copy builders are here too. `UI-STATE-ERROR` and `UI-STATE-INFLIGHT` fix
 * their sentences verbatim, and a sentence assembled inline in JSX is a sentence
 * nobody can read back against the criterion.
 */

import type { TicketPlanCommitLedger, TicketPlanDraftItem } from "../api/types";
import { MAX_ACCEPTANCE_CRITERIA } from "./criterionDrafts";

/** How many edge refs a table cell shows before it says how many are left. */
export const EDGE_REFS_SHOWN = 2;

/**
 * What an existing ticket's external id looks like: a prefix, at least two more
 * words, then its number (`lg-carry-product-820`, `init-tinkercg-build-1`).
 *
 * The client cannot ask the database whether a ticket exists while the operator
 * is still editing a draft, so an edge target that is not a draft ref is read as
 * an existing ticket when it is SHAPED like one. That is the line R3 needs: 33
 * of the reference plan's 236 edges point at tickets predating the plan, and a
 * ref-only resolver would mark every one of them red and disable the commit.
 * A target that is neither — `ghost`, a typo, a ref the operator deleted — is
 * what the `Unresolvable` marker is for.
 */
const EXTERNAL_ID = /^[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}-\d+$/;

export function edgeResolves(target: string, draftRefs: ReadonlySet<string>): boolean {
  return draftRefs.has(target) || EXTERNAL_ID.test(target);
}

/** A draft item with the edges that resolve to nothing already picked out. */
export interface PlanReviewRow {
  item: TicketPlanDraftItem;
  /** Dependency targets that name neither a draft ref nor an existing ticket. */
  unresolvedDependsOn: string[];
  unresolvedRelatedTo: string[];
}

export function planReviewRows(items: TicketPlanDraftItem[]): PlanReviewRow[] {
  const draftRefs = new Set(items.map((item) => item.ref));
  return items.map((item) => ({
    item,
    unresolvedDependsOn: item.depends_on.filter((target) => !edgeResolves(target, draftRefs)),
    unresolvedRelatedTo: item.related_to.filter((target) => !edgeResolves(target, draftRefs)),
  }));
}

export function rowIsUnresolvable(row: PlanReviewRow): boolean {
  return row.unresolvedDependsOn.length > 0 || row.unresolvedRelatedTo.length > 0;
}

/**
 * Every unresolvable EDGE on a row the commit would create.
 *
 * Edges, not rows, because the marker sits on the cell: an item carrying more
 * than three edges needs to be told which of them is the problem. Excluded rows
 * are left out — the commit never creates them or their edges, so blocking on
 * one strands the operator on a row they already said no to.
 */
export function unresolvableEdgeCount(rows: PlanReviewRow[]): number {
  return rows
    .filter((row) => row.item.selected)
    .reduce((total, row) => total + row.unresolvedDependsOn.length + row.unresolvedRelatedTo.length, 0);
}

export const ALL = "all";

export interface PlanReviewFilters {
  workspace: string;
  type: string;
  onlyUnresolvable: boolean;
}

export const NO_FILTERS: PlanReviewFilters = {
  workspace: ALL,
  type: ALL,
  onlyUnresolvable: false,
};

export function filtersAreSet(filters: PlanReviewFilters): boolean {
  return (
    filters.workspace !== ALL || filters.type !== ALL || filters.onlyUnresolvable
  );
}

export type PlanFacet = keyof PlanReviewFilters;

/**
 * The rows a facet's counts are taken over: everything the OTHER facets leave,
 * so a count is what picking that value would give you — the same reading
 * `WorkItemsFilterBar` already uses.
 */
export function rowsForFacet(
  rows: PlanReviewRow[],
  filters: PlanReviewFilters,
  except?: PlanFacet,
): PlanReviewRow[] {
  return rows.filter(
    (row) =>
      (except === "workspace" || filters.workspace === ALL || row.item.workspace_slug === filters.workspace) &&
      (except === "type" || filters.type === ALL || row.item.work_item_type === filters.type) &&
      (except === "onlyUnresolvable" || !filters.onlyUnresolvable || rowIsUnresolvable(row)),
  );
}

export function countBy(rows: PlanReviewRow[], key: (row: PlanReviewRow) => string): Map<string, number> {
  const counts = new Map<string, number>();
  for (const row of rows) counts.set(key(row), (counts.get(key(row)) ?? 0) + 1);
  return counts;
}

export type PlanSortKey = "workspace" | "type" | "title";

export interface PlanSort {
  key: PlanSortKey;
  direction: "asc" | "desc";
}

/** Workspace, then the draft's own parent-first order — never alphabetical by title. */
export const DEFAULT_SORT: PlanSort = { key: "workspace", direction: "asc" };

export interface PlanGroup {
  slug: string;
  rows: PlanReviewRow[];
}

/**
 * The rows as the table draws them: one group per workspace, in the order the
 * draft first names each workspace, and inside a group the draft's own order
 * until the operator sorts by something else.
 *
 * First-appearance order rather than alphabetical because the draft arrives
 * parent-first from the initiative down, so the workspace-less initiative leads
 * and each workspace follows where the plan put it. Sorting reorders rows INSIDE
 * each group; it never dissolves the groups, because a plan read out of
 * hierarchy order cannot be checked against its brief.
 */
export function groupRows(rows: PlanReviewRow[], sort: PlanSort): PlanGroup[] {
  const groups: PlanGroup[] = [];
  const bySlug = new Map<string, PlanGroup>();
  for (const row of rows) {
    const slug = row.item.workspace_slug;
    let group = bySlug.get(slug);
    if (!group) {
      group = { slug, rows: [] };
      bySlug.set(slug, group);
      groups.push(group);
    }
    group.rows.push(row);
  }

  const back = sort.direction === "desc" ? -1 : 1;
  if (sort.key === "workspace") {
    return back === -1 ? [...groups].reverse() : groups;
  }
  const value = (row: PlanReviewRow) =>
    sort.key === "title" ? row.item.title : row.item.work_item_type;
  return groups.map((group) => ({
    slug: group.slug,
    rows: [...group.rows].sort((a, b) => back * value(a).localeCompare(value(b))),
  }));
}

/**
 * How a workspace is named in a group header.
 *
 * Capitalised because the header reads as a heading over the rows, while the
 * raw slug — the thing the operator picks and the commit writes — stays itself
 * in the filter bar and in the draft modal's workspace select.
 */
export function workspaceLabel(slug: string): string {
  if (slug === "") return "No workspace";
  return slug.charAt(0).toUpperCase() + slug.slice(1);
}

/** The refs a cell shows, and how many it did not. */
export function edgeCell(refs: string[]): { shown: string[]; more: number } {
  return {
    shown: refs.slice(0, EDGE_REFS_SHOWN),
    more: Math.max(0, refs.length - EDGE_REFS_SHOWN),
  };
}

export function commitLabel(items: number, workspaces: number): string {
  const itemNoun = items === 1 ? "item" : "items";
  const workspaceNoun = workspaces === 1 ? "workspace" : "workspaces";
  return `Create ${items} ${itemNoun} across ${workspaces} ${workspaceNoun}`;
}

function ledgerCounts(ledger: TicketPlanCommitLedger | null) {
  return {
    items: Object.keys(ledger?.items ?? {}).length,
    totalItems: ledger?.total_items ?? 0,
    edges: ledger?.edges.length ?? 0,
    totalEdges: ledger?.total_edges ?? 0,
  };
}

/** UI-STATE-INFLIGHT, on the button. Counts, never a percentage. */
export function inFlightLabel(ledger: TicketPlanCommitLedger | null): string {
  const { items, totalItems } = ledgerCounts(ledger);
  return `Creating… ${items} / ${totalItems}`;
}

/** UI-STATE-INFLIGHT, in the persistent region. Verbatim. */
export function inFlightCopy(ledger: TicketPlanCommitLedger | null): string {
  const { items, totalItems, edges, totalEdges } = ledgerCounts(ledger);
  return (
    `Creating… ${items} / ${totalItems} items, ${edges} / ${totalEdges} edges. ` +
    "Leave this open; it resumes if it stops."
  );
}

/**
 * UI-STATE-ERROR, verbatim, off the ledger.
 *
 * The item number is what a half-commit's recovery needs, so it is read from
 * the ledger rather than written into the sentence: the criterion's 60 of 129
 * is its example, not its only case.
 */
export function halfCommitCopy(ledger: TicketPlanCommitLedger | null): string {
  const { items, totalItems } = ledgerCounts(ledger);
  return (
    `Creating the plan stopped at item ${items + 1} of ${totalItems}. ${items} items exist. ` +
    "Resume to finish; nothing is created twice."
  );
}

export const EMPTY_DRAFT_COPY =
  "No draft items yet. Scope the brief to propose an initiative, its milestones and the " +
  "tickets under them — one workspace at a time with “Expand”.";

export function noMatchCopy(total: number): string {
  return `No items match these filters. ${total} items in the draft.`;
}

/** The criteria this draft would actually save, counted the way the column holds them. */
export function draftCriteriaCount(item: TicketPlanDraftItem): number {
  return (item.acceptance_criteria ?? []).filter((criterion) => criterion.trim().length > 0).length;
}

export function draftIsOverCap(item: TicketPlanDraftItem): boolean {
  return draftCriteriaCount(item) > MAX_ACCEPTANCE_CRITERIA;
}

/**
 * The over-cap mark for a row, or null when the draft is inside the cap.
 *
 * Studio commits the whole draft as one batch, so a single over-cap item is
 * refused server-side with nothing on screen saying which row. No `UI-*`
 * criterion covers this mark — the cap predates this ticket — and the six
 * columns are fixed, so it rides inside the `Title` cell rather than in a
 * seventh column. It is kept out of the title button's accessible name, which
 * `UI-STATE-KEYBOARD-AND-MOTION` fixes at `Open <title>`.
 */
export function overCapMark(item: TicketPlanDraftItem): string | null {
  const count = draftCriteriaCount(item);
  if (count <= MAX_ACCEPTANCE_CRITERIA) return null;
  return `${count} AC — over the cap of ${MAX_ACCEPTANCE_CRITERIA}`;
}

/**
 * Why the commit is refused before it is sent, or undefined when it is not.
 *
 * Named here rather than in the panel so the sentence the button's `title`
 * carries is the same one whatever renders the button.
 */
export function overCapCommitTitle(items: TicketPlanDraftItem[]): string | undefined {
  const over = items.filter(draftIsOverCap);
  if (over.length === 0) return undefined;
  return `${over
    .map((item) => `"${item.title}"`)
    .join(", ")} holds more than ${MAX_ACCEPTANCE_CRITERIA} acceptance criteria. Remove some, or split the extra onto a second ticket, before committing.`;
}
