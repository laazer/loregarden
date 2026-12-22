/**
 * What the import left behind, said where the operator is already standing.
 *
 * The success path used to navigate to the first created ticket, which
 * unmounted the flow and took the account of what each source file is now
 * represented by with it — the one thing needed before deleting anything in
 * the repository the files came from. So a finished import stays here and
 * offers the navigation as a choice that names its target.
 *
 * `Source files now in loregarden` answers "what can I delete?", so it
 * separates files that are fully represented from files whose items or edges
 * are not, with the reason: a flat list of 56 filenames answers that question
 * wrongly and irreversibly. A ref naming something outside this workspace is
 * reported, never counted against a file (R8/R9).
 */

import type { TicketImportResult, TicketImportSourceFile } from "../api/client";
import { IconCloseButton } from "./IconCloseButton";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";

export interface ImportResultStepProps {
  workspaceSlug: string;
  result: TicketImportResult;
  /** Set when the import came back with items it did not create. */
  partial: { created: number; total: number; errors: string[] } | null;
  onClose: () => void;
  onOpenTicket: (ticketId: string) => void;
}

const LIST_STYLE = { margin: 0, paddingLeft: 18, fontSize: "var(--fs-small)" } as const;

function SourceFileList({
  files,
  tone,
}: {
  files: TicketImportSourceFile[];
  tone: "complete" | "incomplete";
}) {
  if (files.length === 0) return null;
  return (
    <>
      <div className="modal-field-label" style={{ marginTop: 8 }}>
        {tone === "complete" ? "Fully represented" : "Not fully represented"}
      </div>
      <ul style={{ ...LIST_STYLE, color: tone === "complete" ? "var(--txm)" : "var(--amb)" }}>
        {files.map((file) => (
          <li key={file.source_path || file.source_relative_path}>
            <span className="import-source-file-name" title={file.source_path}>
              {file.source_relative_path || file.source_path}
            </span>
            {file.external_ids.length > 0 && <> — {file.external_ids.join(", ")}</>}
            {file.edges_created > 0 && <> · {file.edges_created} edge{file.edges_created === 1 ? "" : "s"}</>}
            {tone === "incomplete" && file.incomplete_reason && <> — {file.incomplete_reason}</>}
          </li>
        ))}
      </ul>
    </>
  );
}

function SourceFilesSection({ files }: { files: TicketImportSourceFile[] }) {
  if (files.length === 0) return null;
  return (
    <div className="modal-field">
      <div className="modal-field-label">Source files now in loregarden</div>
      <SourceFileList files={files.filter((file) => file.complete)} tone="complete" />
      <SourceFileList files={files.filter((file) => !file.complete)} tone="incomplete" />
    </div>
  );
}

function UnresolvedRefsSection({ refs }: { refs: string[] }) {
  if (refs.length === 0) return null;
  return (
    <div className="modal-field">
      <div className="modal-field-label">Dependency lines that produced no edge</div>
      <ul style={{ ...LIST_STYLE, color: "var(--txm)" }}>
        {refs.map((ref) => (
          <li key={ref}>{ref}</li>
        ))}
      </ul>
    </div>
  );
}

export function ImportTicketsResultStep({
  workspaceSlug,
  result,
  partial,
  onClose,
  onOpenTicket,
}: ImportResultStepProps) {
  const sourceFiles = result.source_files ?? [];
  const unresolved = result.unresolved_refs ?? [];
  const edges = result.edges_created ?? 0;
  const firstFile = sourceFiles.find((file) => file.ticket_ids.length > 0);
  const openLabel = firstFile?.external_ids[0] ?? "";
  const openTicketId = firstFile?.ticket_ids[0] ?? "";

  return (
    <ModalShell
      open
      onDismiss={onClose}
      labelledBy="import-tickets-title"
      panelClassName="import-confirm-modal"
    >
      <div className="modal-header">
        <div>
          <div className="state-label">{workspaceSlug}</div>
          <h2 id="import-tickets-title" className="modal-title">
            {partial
              ? "Some work items were not imported"
              : `Imported ${result.created_count} work item${result.created_count === 1 ? "" : "s"}`}
          </h2>
          <p className="modal-subtitle">
            {partial
              ? `${partial.created} of ${partial.total} created. Fix the others and import only those again.`
              : `${edges} dependency ${edges === 1 ? "edge" : "edges"} created from ${
                  sourceFiles.length
                } source file${sourceFiles.length === 1 ? "" : "s"}.`}
          </p>
        </div>
        {/* The success step's way out is the footer's own `Close`; a second
            control with the same name in the corner is two buttons answering to
            one word. The partial step keeps the icon it has always had. */}
        {partial && <IconCloseButton onClick={onClose} />}
      </div>

      <div
        className="modal-body scroll-focus-ring"
        role="group"
        aria-label={partial ? "What was not imported" : "What this import created"}
        tabIndex={0}
      >
        {partial && (
          <div className="modal-field">
            <div className="modal-field-label">Not imported</div>
            <ul style={{ ...LIST_STYLE, color: "var(--rdl)" }}>
              {partial.errors.map((error, index) => (
                <li key={`${index}:${error}`}>{error}</li>
              ))}
            </ul>
          </div>
        )}
        {!partial && (
          <div className="modal-field">
            <div className="modal-field-label">Edges created</div>
            <div style={{ fontSize: "var(--fs-body)", color: "var(--txm)" }}>
              <strong style={{ color: "var(--tx)" }}>{edges}</strong> dependency{" "}
              {edges === 1 ? "line became an edge" : "lines became edges"}
              {unresolved.length > 0 && <>; {unresolved.length} produced none</>}.
            </div>
          </div>
        )}
        <UnresolvedRefsSection refs={unresolved} />
        <SourceFilesSection files={sourceFiles} />
      </div>

      <div className="modal-footer">
        {!partial && openTicketId && (
          <Button
            variant="primary"
            autoFocus
            style={{ order: 2 }}
            onClick={() => onOpenTicket(openTicketId)}
          >
            Open {openLabel || openTicketId}
          </Button>
        )}
        <Button variant="secondary" style={{ order: 1 }} onClick={onClose}>
          Close
        </Button>
      </div>
    </ModalShell>
  );
}
