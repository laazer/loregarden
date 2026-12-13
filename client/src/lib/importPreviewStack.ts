/**
 * What the preview stack shows, and in what order.
 *
 * The collapse threshold is the shared `REPEATED` constant, not a second 12:
 * past a dozen summaries of equal weight the operator is reading a table, and
 * two copies of that judgement drift apart.
 *
 * "Cannot import as read" is asked of `validateImportDraft` and nowhere else.
 * A second copy inside a card fails silently, with the filter's count
 * disagreeing with the Import blockers it is meant to name.
 */

import type { TicketImportItem } from "../api/client";
import {
  type ImportBatchParent,
  type ImportDraftIssue,
  importDraftIssues,
} from "./importTicketPreview";
import { REPEATED } from "./usabilityCheck";

/** Past this many cards the stack renders collapsed. */
export const COLLAPSE_ABOVE = REPEATED;

/** The filter beside the stack. */
export type ImportPreviewFilter = "attention" | "all";

/** Does this one item block the import as it currently reads? */
export function importItemNeedsAttention(
  ticket: TicketImportItem,
  batchParent: ImportBatchParent | null = null,
): boolean {
  return importDraftIssues([ticket], batchParent).length > 0;
}

/**
 * The Import blockers, folded once the list itself is the problem.
 *
 * 56 parentless tasks produce 56 copies of one sentence — past `REPEATED` that
 * is a wall rather than a list, and the operator cannot see that every one of
 * them says the same thing. At or under the threshold every issue is named in
 * full, because a count is worse than the names when the names fit.
 */
export function groupImportBlockers(issues: ImportDraftIssue[]): string[] {
  return foldByReason(issues);
}

/**
 * The same fold over the preview's own warnings, which arrive pre-formatted.
 *
 * The fold is sentence-agnostic, and deliberately so: the preview no longer
 * makes any statement about an item's parent — `importDraftIssues` answers that
 * live — so what fills this field is whatever parse-time note the parser emits,
 * one per file. At the corpus's 56 files that is still 56 copies of one
 * sentence, the wall `REPEATED` names, in a section the operator reads right
 * above a live Import button. A line carrying no `: ` is its own reason and
 * simply stays verbatim, so an unfamiliar note is never folded into a count
 * that hides it.
 */
export function foldRepeatedImportNotes(notes: string[]): string[] {
  return foldByReason(
    notes.map((note) => {
      const split = note.indexOf(": ");
      return split === -1
        ? { label: "", reason: note }
        : { label: note.slice(0, split), reason: note.slice(split + 2) };
    }),
  );
}

/** One row per issue while they fit; past `REPEATED`, one row per reason. */
function foldByReason(issues: ImportDraftIssue[]): string[] {
  const format = (issue: ImportDraftIssue) =>
    issue.label ? `${issue.label}: ${issue.reason}` : issue.reason;
  if (issues.length <= REPEATED) return issues.map(format);

  const byReason = new Map<string, string[]>();
  for (const issue of issues) {
    const labels = byReason.get(issue.reason);
    if (labels) labels.push(issue.label);
    else byReason.set(issue.reason, [issue.label]);
  }

  return [...byReason].map(([reason, labels]) => {
    const named = labels.filter(Boolean);
    if (named.length === 0) return reason;
    if (named.length === 1) return `${named[0]}: ${reason}`;
    const rest = named.length - 3;
    return (
      `${named.length} items — ${reason}: ${named.slice(0, 3).join(", ")}` +
      (rest > 0 ? ` and ${rest} more` : "")
    );
  });
}

/** The file a card came from, as the operator browsed to it. */
export function importSourceDisplayPath(ticket: TicketImportItem): string {
  return ticket.source_relative_path?.trim() || ticket.source_label?.trim() || "";
}

/** The source filename, which is what the stack is ordered by. */
export function importSourceSortKey(ticket: TicketImportItem): string {
  return ticket.source_label?.trim() || importSourceDisplayPath(ticket);
}

/**
 * The file items in source-filename order, carrying their index into the draft
 * array so an edit still writes back to the right item.
 *
 * Ordered by filename rather than arrival, and never re-ordered by an edit:
 * a stack that moved a card as its title was typed would lose the operator's
 * place in 56 of them.
 */
export function orderedImportFileItems(
  drafts: TicketImportItem[],
): Array<{ ticket: TicketImportItem; index: number }> {
  return drafts
    .map((ticket, index) => ({ ticket, index }))
    .filter((entry) => entry.ticket.source_format !== "quick")
    .sort((a, b) => {
      const byName = importSourceSortKey(a.ticket).localeCompare(importSourceSortKey(b.ticket));
      return byName !== 0 ? byName : a.index - b.index;
    });
}

/** What an operator who chose files and got nothing back needs to read. */
export function emptyImportBatchMessage(fileCount: number): string {
  return (
    `No work items were found in the ${fileCount} file${fileCount === 1 ? "" : "s"} you chose. ` +
    "A markdown file needs a top-level heading for its title, and dependency lines " +
    'under a "## Dependencies" heading.'
  );
}
