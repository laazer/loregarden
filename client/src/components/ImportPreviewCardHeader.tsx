/**
 * A preview card's header: its one row when the stack is collapsed.
 *
 * Past twelve cards the stack renders each item as this row alone — index,
 * source filename, title, work-item type and one chip per dependency STATE —
 * and the row is the `<button aria-expanded>` that opens the item's fields in
 * place. A state is chipped once: the busiest file in the corpus carries four
 * in-batch lines, and four identical chips would defeat the row.
 *
 * At twelve or fewer there is nothing to disclose, so the header is a plain
 * label rather than a control that does nothing.
 */

import type { TicketImportItem } from "../api/client";
import { distinctDependencyChips } from "../lib/importDependencyChips";
import { importSourceSortKey } from "../lib/importPreviewStack";
import { workItemTypeLabel } from "../lib/workItemHierarchy";
import { Button } from "./ui/Button";
import { StatusChip } from "./ui/StatusChip";

interface ImportPreviewCardHeaderProps {
  ticket: TicketImportItem;
  /** 1-based position in the rendered stack, not the draft array's index. */
  position: number;
  total: number;
  collapsible: boolean;
  expanded: boolean;
  onToggle: () => void;
  disabled?: boolean;
}

export function ImportPreviewCardHeader({
  ticket,
  position,
  total,
  collapsible,
  expanded,
  onToggle,
  disabled = false,
}: ImportPreviewCardHeaderProps) {
  const source = importSourceSortKey(ticket) || ticket.title;

  if (!collapsible) {
    if (total <= 1) return null;
    return (
      <div className="import-preview-card-header">
        <span className="import-preview-card-index">
          {position} / {total}
        </span>
        <span className="import-preview-card-source">{source}</span>
      </div>
    );
  }

  return (
    <Button
      variant="plain"
      className="import-preview-card-header import-preview-card-disclosure-header"
      aria-expanded={expanded}
      disabled={disabled}
      onClick={onToggle}
    >
      <span
        className="import-preview-disclosure"
        data-expanded={expanded ? "true" : "false"}
        aria-hidden="true"
      />
      {/* The position alone: in a collapsed stack the row is one of `total`
          already, and `n / 56` on every row costs the title its width. */}
      <span className="import-preview-card-index">{position}</span>
      <span className="import-preview-card-source">{source}</span>
      <span className="import-preview-card-title">{ticket.title || "Untitled"}</span>
      <span className="import-preview-card-type">{workItemTypeLabel(ticket.work_item_type)}</span>
      {distinctDependencyChips(ticket.depends_on).map((chip) => (
        <StatusChip key={chip.label} tone={chip.tone} label={chip.label} />
      ))}
    </Button>
  );
}
