import { IconCloseButton } from "./IconCloseButton";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import {
  ImportTicketFileExplorer,
  type SelectedImportFile,
} from "./ImportTicketFileExplorer";
import { selectedImportFileList } from "../lib/importTicketFiles";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";

export type ImportMode = "regular" | "smart";

export interface ImportTicketsModalProps {
  open: boolean;
  workspaceSlug: string;
  initialBrowsePath?: string;
  isLoading: boolean;
  errorMessage?: string | null;
  onClose: () => void;
  /** The chosen paths, the mode, and the directory the picker was browsing. */
  onContinue: (
    filePaths: string[],
    mode: ImportMode,
    browseRoot: string,
  ) => void | Promise<void>;
  initialMode?: ImportMode;
  /** Hide the Regular/Smart selector and lock the modal to `initialMode`. */
  lockMode?: boolean;
  /**
   * Identifies one picking session. `open` alone cannot tell a fresh open from a
   * return out of a later step (the confirm step's `Back to files` closes this
   * picker and reopens it), so a caller that can send the operator back here
   * names the session and bumps the key only on a genuine open: the same key
   * coming back means keep what they picked. A caller that sends none keeps the
   * older behaviour — every open starts clean.
   */
  sessionKey?: string | number;
}

function normalizeInitialMode(mode: unknown): ImportMode {
  return mode === "smart" ? "smart" : "regular";
}

export function ImportTicketsModal({
  open,
  workspaceSlug,
  initialBrowsePath = ".",
  isLoading,
  errorMessage,
  onClose,
  onContinue,
  initialMode = "regular",
  lockMode = false,
  sessionKey,
}: ImportTicketsModalProps) {
  const normalizedInitialMode = normalizeInitialMode(initialMode);
  const [selectedFiles, setSelectedFiles] = useState<Map<string, SelectedImportFile>>(new Map());
  const [mode, setMode] = useState<ImportMode>(normalizedInitialMode);
  const [hasSubmitted, setHasSubmitted] = useState(false);
  // Where the operator actually is, not where the picker opened: every source
  // path shown on a preview card is relative to this, and `initialBrowsePath`
  // is only the seed.
  const [browseRoot, setBrowseRoot] = useState(initialBrowsePath);
  // Where to reopen the explorer when the operator comes back mid-session;
  // empty on a fresh open, where the explorer's own start path is the answer.
  const [restoreBrowsePath, setRestoreBrowsePath] = useState("");
  // The session this picker last cleared itself for; see `sessionKey`.
  const lastResetSession = useRef<string | null>(null);
  const descriptionId = useId();

  // Two options, so every arrow lands on the other one. Focus goes with the
  // choice: the group is a single tab stop, on the checked option.
  const handleModeKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (isLoading || !event.key.startsWith("Arrow")) return;
    event.preventDefault();
    const next: ImportMode = mode === "regular" ? "smart" : "regular";
    setMode(next);
    event.currentTarget.querySelector<HTMLElement>(`[data-mode="${next}"]`)?.focus();
  };

  useEffect(() => {
    if (!open) return;
    // The guard against a duplicate submission belongs to one press, never to a
    // session: leaving it set would reopen the picker with Continue dead.
    setHasSubmitted(false);
    const session = sessionKey === undefined ? null : `session:${sessionKey}`;
    if (session !== null && lastResetSession.current === session) {
      // A return, not a fresh open: keep the files, and reopen the explorer in
      // the folder they were picked from. That folder is the root every source
      // path is shown relative to (UI-PROVENANCE), so letting the explorer fall
      // back to its start path would silently re-root the provenance of files
      // the operator never re-picked.
      setRestoreBrowsePath(browseRoot);
      return;
    }
    lastResetSession.current = session;
    setSelectedFiles(new Map());
    setMode(normalizedInitialMode);
    setBrowseRoot(initialBrowsePath);
    setRestoreBrowsePath("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, sessionKey]);

  // A new onContinue means the caller is offering a fresh submission path
  // (e.g. a retry handler); don't leave the button stuck disabled from a
  // guard raised against the previous callback.
  useEffect(() => {
    setHasSubmitted(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onContinue]);

  if (!open) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="import-tickets-picker-title">{null}</ModalShell>;
  }

  const selected = selectedImportFileList(selectedFiles);
  const canContinue = selected.length > 0 && !isLoading && !hasSubmitted;

  const toggleFile = (file: SelectedImportFile, checked: boolean) => {
    setSelectedFiles((current) => {
      const next = new Map(current);
      if (checked) {
        next.set(file.path, file);
      } else {
        next.delete(file.path);
      }
      return next;
    });
  };

  const toggleFiles = (files: SelectedImportFile[], checked: boolean) => {
    setSelectedFiles((current) => {
      const next = new Map(current);
      for (const file of files) {
        if (checked) {
          next.set(file.path, file);
        } else {
          next.delete(file.path);
        }
      }
      return next;
    });
  };

  const handleContinue = () => {
    if (!canContinue) return;
    // Guard synchronously so rapid/duplicate clicks before a re-render can't
    // fire onContinue more than once for a given submission.
    setHasSubmitted(true);
    try {
      const result = onContinue(selected.map((file) => file.path), mode, browseRoot);
      if (result instanceof Promise) {
        result.catch(() => {
          // silent-ok: the failure belongs to the caller's mutation, which
          // hands it back as the `errorMessage` prop this modal renders.
        });
      }
    } catch {
      // silent-ok: same owner as above — a synchronous throw from onContinue
      // still reaches the operator through the rendered `errorMessage` prop.
    }
  };

  return (
    <ModalShell open onDismiss={isLoading ? undefined : () => onClose()} labelledBy="import-tickets-picker-title">
      <div className="modal-header">
        <div>
          <div className="state-label">{workspaceSlug}</div>
          <h2 id="import-tickets-picker-title" className="modal-title">
            Import work items
          </h2>
          <p className="modal-subtitle">
            {lockMode && mode === "smart"
              ? "Select ticket files to open as a scoping session in Ticket Studio."
              : "Select ticket files to import from the repository."}
          </p>
        </div>
        <IconCloseButton disabled={isLoading} onClick={onClose} />
      </div>

      <div className="modal-body">
        {!lockMode && (
        <div className="modal-field">
          <div
            role="radiogroup"
            aria-label="Import mode"
            onKeyDown={handleModeKeyDown}
          >
            <Button
              variant="plain"
              role="radio"
              aria-checked={mode === "regular"}
              data-mode="regular"
              tabIndex={mode === "regular" ? 0 : -1}
              aria-describedby={descriptionId}
              disabled={isLoading}
              onClick={() => !isLoading && setMode("regular")}
              className="import-mode-option"
            >
              Regular import
            </Button>
            <Button
              variant="plain"
              role="radio"
              aria-checked={mode === "smart"}
              data-mode="smart"
              tabIndex={mode === "smart" ? 0 : -1}
              aria-describedby={descriptionId}
              title="Smart import hands the work items to Baxter, who proposes them as a ticket plan you review in chat"
              disabled={isLoading}
              onClick={() => !isLoading && setMode("smart")}
              className="import-mode-option"
            >
              Smart import
            </Button>
          </div>
          <p id={descriptionId} style={{ fontSize: "var(--fs-small)", color: "var(--txm)", margin: "6px 0 0 0" }}>
            Smart import opens a Baxter chat that proposes the items as a plan you review and create; Regular import creates them as they are.
          </p>
        </div>
        )}

        {errorMessage && (
          <p className="modal-hint" style={{ color: "var(--rdl)" }}>
            {errorMessage}
          </p>
        )}

        <ImportTicketFileExplorer
          explorerKey={`import-tickets-${workspaceSlug}`}
          selectedFiles={selectedFiles}
          onToggleFile={toggleFile}
          onToggleFiles={toggleFiles}
          disabled={isLoading}
          startPath={initialBrowsePath}
          navigateTo={restoreBrowsePath}
          onCurrentPathChange={setBrowseRoot}
        />

        {selected.length > 0 && (
          <div className="modal-field" style={{ marginTop: 12 }}>
            <div className="modal-field-label">
              Selected ({selected.length})
            </div>
            <ul
              className="import-selected-list scroll-focus-ring"
              aria-label="Selected ticket files"
              tabIndex={0}
              style={{ margin: 0, paddingLeft: 18, fontSize: "var(--fs-small)", color: "var(--txm)" }}
            >
              {selected.map((file) => (
                <li key={file.path}>{file.repo_path}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      <div className="modal-footer">
        {/* Live while files are read: reading has written nothing, so there is
            something to abandon and no half-done state to leave behind.
            Escape and the backdrop stay inert, so leaving is a deliberate press. */}
        <Button variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button
          variant="primary"
          disabled={!canContinue}
          onClick={handleContinue}
        >
          {isLoading
            ? `Reading ${selected.length} file${selected.length === 1 ? "" : "s"}…`
            : `Continue with ${selected.length || 0} file${selected.length === 1 ? "" : "s"}`}
        </Button>
      </div>
    </ModalShell>
  );
}
