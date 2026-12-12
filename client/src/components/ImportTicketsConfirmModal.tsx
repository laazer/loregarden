import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import {
  api,
  type TicketImportItem,
  type TicketImportPreviewResponse,
  type TicketImportResult,
} from "../api/client";
import {
  quickCreateCapability,
  quickCreateFeature,
  quickCreateMilestone,
} from "../lib/importQuickCreate";
import {
  COLLAPSE_ABOVE,
  emptyImportBatchMessage,
  importItemNeedsAttention,
  orderedImportFileItems,
  type ImportPreviewFilter,
} from "../lib/importPreviewStack";
import {
  applyMilestoneToTicket,
  buildImportMilestoneOptions,
  validateImportDraft,
} from "../lib/importTicketPreview";
import { workItemTypeLabel } from "../lib/workItemHierarchy";
import { IconCloseButton } from "./IconCloseButton";
import { ImportQuickCreate } from "./ImportQuickCreate";
import { ImportTicketPreviewCard } from "./ImportTicketPreviewCard";
import { ImportTicketsResultStep } from "./ImportTicketsResultStep";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";
import { Select } from "./ui/Select";

/** An import that came back with tickets it did not create, and why. */
export interface PartialImport {
  created: number;
  total: number;
  errors: string[];
}

export interface ImportTicketsConfirmModalProps {
  open: boolean;
  workspaceSlug: string;
  preview: TicketImportPreviewResponse | null;
  isImporting: boolean;
  importError?: string | null;
  partial: PartialImport | null;
  /** The finished import, which the result step reports instead of navigating away. */
  result?: TicketImportResult | null;
  /** How many files the operator chose, for the empty state's own sentence. */
  fileCount?: number;
  onClose: () => void;
  /** Back to the picker with the previous selection intact. */
  onBackToFiles?: () => void;
  onOpenTicket?: (ticketId: string) => void;
  /** Starts the import. A failure comes back as `importError`, so there is nothing to await. */
  onConfirm: (tickets: TicketImportItem[]) => void;
}

const LIST_STYLE = { margin: 0, paddingLeft: 18, fontSize: "var(--fs-small)" } as const;

/**
 * The confirm step for a batch of parsed work items, at the volume the real
 * corpus has: 56 source files and 82 dependency lines.
 *
 * It answers one question — if I import these files, which work items and
 * which of their dependency lines will exist in loregarden afterwards, and
 * what is left over — and the three figures in its Summary come from the
 * server's own resolver, never from a recount of the drafts (D1): the counts
 * an operator reads must be the ones the import will act on.
 *
 * Past twelve cards the stack renders collapsed, the filter defaults to the
 * items that cannot import as read, and both the filter and the Import
 * blockers ask `validateImportDraft` — one predicate, so a count and a blocker
 * list cannot disagree.
 *
 * The filter sits in the action bar rather than above the stack so the Import
 * button is one Tab from it: with 56 cards above the footer, a filter at the
 * top of the stack puts three hundred field stops between narrowing the batch
 * and importing it.
 */
export function ImportTicketsConfirmModal({
  open,
  workspaceSlug,
  preview,
  isImporting,
  importError,
  partial,
  result = null,
  fileCount = 0,
  onClose,
  onBackToFiles,
  onOpenTicket,
  onConfirm,
}: ImportTicketsConfirmModalProps) {
  const [draftTickets, setDraftTickets] = useState<TicketImportItem[]>([]);
  const [bulkMilestoneId, setBulkMilestoneId] = useState("");
  const [filter, setFilter] = useState<ImportPreviewFilter>("all");
  const [expandedIndexes, setExpandedIndexes] = useState<ReadonlySet<number>>(new Set());
  const bulkMilestoneFieldId = useId();
  const seededBatch = useRef("");

  useEffect(() => {
    if (!open || !preview) return;
    // Keyed on the batch, not on the response object: a parent that re-renders
    // with an equal preview (a failed import coming back as `importError` does
    // exactly that) would otherwise throw away every edit the operator made,
    // which is the one thing the failure message promises is still here.
    const signature = `${preview.total}:${preview.tickets
      .map((ticket) => ticket.source_path || ticket.source_label || ticket.title)
      .join("|")}`;
    if (seededBatch.current === signature) return;
    seededBatch.current = signature;
    const seeded = preview.tickets.map((ticket) => ({ ...ticket }));
    setDraftTickets(seeded);
    setBulkMilestoneId("");
    setExpandedIndexes(new Set());
    // Decided once per preview, not per keystroke: a filter that flipped to
    // All the moment the last blocker was fixed would move the stack under the
    // operator mid-edit.
    const entries = orderedImportFileItems(seeded);
    const needing = entries.filter((entry) => importItemNeedsAttention(entry.ticket)).length;
    setFilter(entries.length > COLLAPSE_ABOVE && needing > 0 ? "attention" : "all");
  }, [open, preview]);

  const workspaceTickets = useQuery({
    queryKey: ["tickets", "import-preview", workspaceSlug],
    queryFn: () => api.tickets({ workspace: workspaceSlug }),
    enabled: open && !!workspaceSlug,
  });
  const existingTickets = useMemo(() => workspaceTickets.data ?? [], [workspaceTickets.data]);
  const optionsLoading = workspaceTickets.isPending;

  const milestoneOptions = useMemo(
    () => buildImportMilestoneOptions(existingTickets, draftTickets),
    [existingTickets, draftTickets],
  );

  const draftIssues = useMemo(() => validateImportDraft(draftTickets), [draftTickets]);
  const orderedItems = useMemo(() => orderedImportFileItems(draftTickets), [draftTickets]);
  const attentionItems = useMemo(
    () => orderedItems.filter((entry) => importItemNeedsAttention(entry.ticket)),
    [orderedItems],
  );
  const quickContainers = useMemo(
    () => draftTickets.filter((ticket) => ticket.source_format === "quick"),
    [draftTickets],
  );

  const parseErrors = preview?.errors ?? [];
  const hasTickets = orderedItems.length > 0;
  const collapsible = orderedItems.length > COLLAPSE_ABOVE;
  const visibleItems = filter === "attention" ? attentionItems : orderedItems;
  const canImport =
    hasTickets && parseErrors.length === 0 && draftIssues.length === 0 && !isImporting;

  if (!open || !preview) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="import-tickets-title">{null}</ModalShell>;
  }

  if (partial || result) {
    return (
      <ImportTicketsResultStep
        workspaceSlug={workspaceSlug}
        result={result ?? { created_count: partial?.created ?? 0, ticket_ids: [], errors: partial?.errors ?? [] }}
        partial={partial}
        onClose={onClose}
        onOpenTicket={(ticketId) => onOpenTicket?.(ticketId)}
      />
    );
  }

  const updateTicket = (index: number, ticket: TicketImportItem) => {
    setDraftTickets((current) => current.map((item, i) => (i === index ? ticket : item)));
  };

  const toggleExpanded = (index: number) => {
    setExpandedIndexes((current) => {
      const next = new Set(current);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const applyBulkMilestone = () => {
    const milestone = milestoneOptions.find((option) => option.external_id === bulkMilestoneId);
    if (!milestone) return;
    setDraftTickets((current) => current.map((ticket) => applyMilestoneToTicket(ticket, milestone)));
  };

  const handleQuickCreateMilestone = (title: string, ticketIndex?: number) => {
    setDraftTickets((current) => {
      const outcome = quickCreateMilestone(current, title, existingTickets, ticketIndex);
      if (ticketIndex === undefined) setBulkMilestoneId(outcome.created.external_id ?? "");
      return outcome.drafts;
    });
  };

  const handleQuickCreateCapability = (title: string, featureKey: string, ticketIndex: number) =>
    setDraftTickets((current) =>
      quickCreateCapability(current, title, featureKey, existingTickets, ticketIndex),
    );

  const handleQuickCreateFeature = (title: string, milestoneKey: string, ticketIndex: number) =>
    setDraftTickets((current) =>
      quickCreateFeature(current, title, milestoneKey, existingTickets, ticketIndex),
    );

  const importLabel = isImporting
    ? `Importing ${draftTickets.length} item${draftTickets.length === 1 ? "" : "s"}…`
    : `Import ${draftTickets.length} item${draftTickets.length === 1 ? "" : "s"}`;

  return (
    <ModalShell open onDismiss={isImporting ? undefined : onClose} labelledBy="import-tickets-title" panelClassName="import-confirm-modal">
      <div className="modal-header">
        <div>
          <div className="state-label">{workspaceSlug}</div>
          <h2 id="import-tickets-title" className="modal-title">
            Import work items
          </h2>
          <p className="modal-subtitle">
            Review parsed fields, assign milestones, and confirm before importing.
          </p>
        </div>
        <IconCloseButton disabled={isImporting} onClick={onClose} />
      </div>

      <div className="modal-body">
        <div className="modal-field">
          <div className="modal-field-label">Summary</div>
          <div style={{ fontSize: "var(--fs-body)", lineHeight: 1.55, color: "var(--txm)" }}>
            {hasTickets ? (
              <ImportBatchSummary preview={preview} itemCount={orderedItems.length} />
            ) : (
              emptyImportBatchMessage(fileCount)
            )}
            {quickContainers.length > 0 && (
              <>
                {" "}
                Plus {quickContainers.length} new container
                {quickContainers.length === 1 ? "" : "s"}.
              </>
            )}
          </div>
        </div>

        {hasTickets && (
          <div className="modal-field">
            <label htmlFor={bulkMilestoneFieldId} className="modal-field-label">Assign milestone to all</label>
            <div className="import-bulk-milestone-row">
              <Select
                id={bulkMilestoneFieldId}
                className="btn-secondary filter-select"
                style={{ flex: 1, fontSize: "var(--fs-small)" }}
                value={bulkMilestoneId}
                disabled={isImporting || optionsLoading}
                onChange={(event) => setBulkMilestoneId(event.target.value)}
              >
                <option value="">{optionsLoading ? "Loading milestones…" : "Choose milestone…"}</option>
                {milestoneOptions.map((option) => (
                  <option key={`bulk-${option.source}-${option.external_id}`} value={option.external_id}>
                    {option.external_id} · {option.title}
                    {option.source === "quick" ? " (new)" : option.source === "import" ? " (import)" : ""}
                  </option>
                ))}
              </Select>
              <Button
                variant="secondary" className="btn-compact"
                disabled={isImporting || !bulkMilestoneId}
                onClick={applyBulkMilestone}
              >
                Apply to all
              </Button>
              <ImportQuickCreate
                label="+ Milestone"
                placeholder="New milestone title"
                actionLabel="Add"
                disabled={isImporting}
                onSubmit={(title) => handleQuickCreateMilestone(title)}
              />
            </div>
          </div>
        )}

        {parseErrors.length > 0 && (
          <div className="modal-field">
            <div className="modal-field-label">Parse errors</div>
            <ul style={{ ...LIST_STYLE, color: "var(--rdl)" }}>
              {parseErrors.map((error) => (
                <li key={error}>{error}</li>
              ))}
            </ul>
          </div>
        )}

        {draftIssues.length > 0 && (
          <div className="modal-field">
            <div className="modal-field-label">Import blockers</div>
            <ul style={{ ...LIST_STYLE, color: "var(--amb)" }}>
              {draftIssues.map((issue) => (
                <li key={issue}>{issue}</li>
              ))}
            </ul>
          </div>
        )}

        {preview.warnings.length > 0 && draftIssues.length === 0 && (
          <div className="modal-field">
            <div className="modal-field-label">Notes</div>
            <ul style={{ ...LIST_STYLE, color: "var(--txm)" }}>
              {preview.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </div>
        )}

        {quickContainers.length > 0 && (
          <div className="modal-field">
            <div className="modal-field-label">New containers</div>
            <ul className="import-quick-container-list">
              {quickContainers.map((ticket) => (
                <li key={ticket.external_id ?? ticket.title}>
                  <span style={{ color: "var(--tx)" }}>{ticket.title}</span>
                  {" · "}
                  {workItemTypeLabel(ticket.work_item_type)}
                  {ticket.external_id ? ` · ${ticket.external_id}` : ""}
                </li>
              ))}
            </ul>
          </div>
        )}

        {hasTickets && (
          <div className="modal-field">
            <div className="modal-field-label">
              {orderedItems.length === 1 ? "Ticket preview" : "Ticket previews"}
            </div>
            <div className="import-preview-stack">
              {visibleItems.map((entry, position) => (
                <ImportTicketPreviewCard
                  key={`${entry.ticket.source_label}-${entry.index}`}
                  ticket={entry.ticket}
                  index={entry.index}
                  position={position + 1}
                  total={orderedItems.length}
                  collapsible={collapsible}
                  expanded={
                    expandedIndexes.has(entry.index) || importItemNeedsAttention(entry.ticket)
                  }
                  onToggleExpanded={() => toggleExpanded(entry.index)}
                  milestoneOptions={milestoneOptions}
                  existingTickets={existingTickets}
                  batchTickets={draftTickets}
                  disabled={isImporting}
                  optionsLoading={optionsLoading}
                  onChange={(updated) => updateTicket(entry.index, updated)}
                  onQuickCreateMilestone={handleQuickCreateMilestone}
                  onQuickCreateCapability={handleQuickCreateCapability}
                  onQuickCreateFeature={handleQuickCreateFeature}
                />
              ))}
            </div>
          </div>
        )}

        {importError && (
          <p className="modal-hint" style={{ color: "var(--rdl)" }}>
            {`Could not import: ${importError}. Your edits are still here — fix the item it names and press Import again.`}
          </p>
        )}
      </div>

      <div className="modal-footer import-confirm-footer">
        {hasTickets && (
          <div className="import-attention-filter" role="group" aria-label="Narrow the batch">
            <Button
              variant="plain"
              className="import-mode-option"
              autoFocus
              aria-pressed={filter === "attention"}
              disabled={isImporting}
              onClick={() => setFilter("attention")}
            >
              Needs attention · {attentionItems.length} of {orderedItems.length}
            </Button>
            <Button
              variant="plain"
              className="import-mode-option"
              aria-pressed={filter === "all"}
              disabled={isImporting}
              onClick={() => setFilter("all")}
            >
              All · {orderedItems.length}
            </Button>
          </div>
        )}
        {/* Primary first in the DOM, last on screen (`order`): the action is one
            Tab from the filter, past no card's fields, which is what 56 cards
            between the two would otherwise cost a keyboard operator. */}
        <Button
          variant="primary"
          style={{ order: 4 }}
          disabled={!canImport}
          onClick={() => onConfirm(draftTickets)}
        >
          {importLabel}
        </Button>
        {onBackToFiles && (
          <Button variant="secondary" style={{ order: 3 }} disabled={isImporting} onClick={onBackToFiles}>
            Back to files
          </Button>
        )}
        <Button variant="secondary" style={{ order: 2 }} disabled={isImporting} onClick={onClose}>
          Cancel
        </Button>
      </div>
    </ModalShell>
  );
}

/** The three figures the whole batch turns on, all of them the server's own. */
function ImportBatchSummary({
  preview,
  itemCount,
}: {
  preview: TicketImportPreviewResponse;
  itemCount: number;
}) {
  const lines = preview.dependency_line_count ?? 0;
  const edges = preview.edge_count ?? 0;
  const outside = preview.outside_workspace_count ?? 0;
  return (
    <>
      <strong style={{ color: "var(--tx)" }}>{itemCount}</strong> work item
      {itemCount === 1 ? "" : "s"} and <strong style={{ color: "var(--tx)" }}>{lines}</strong>{" "}
      dependency line{lines === 1 ? "" : "s"}:{" "}
      <strong style={{ color: "var(--tx)" }}>{edges}</strong> will become edges,{" "}
      <strong style={{ color: "var(--tx)" }}>{outside}</strong> name something outside this
      workspace.
    </>
  );
}
