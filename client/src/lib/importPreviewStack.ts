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
import { validateImportDraft } from "./importTicketPreview";
import { REPEATED } from "./usabilityCheck";

/** Past this many cards the stack renders collapsed. */
export const COLLAPSE_ABOVE = REPEATED;

/** The filter beside the stack. */
export type ImportPreviewFilter = "attention" | "all";

/** Does this one item block the import as it currently reads? */
export function importItemNeedsAttention(ticket: TicketImportItem): boolean {
  return validateImportDraft([ticket]).length > 0;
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
