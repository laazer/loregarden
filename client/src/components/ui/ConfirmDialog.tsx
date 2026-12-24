/**
 * The confirm step a consequential action goes through.
 *
 * Memory's curation actions — discredit, restore, merge, supersede, withdraw —
 * change what every future agent run is briefed with, and the ones that rewrite
 * a learning ask why: the reason is stored with the change in the node's
 * version history, where the next person to wonder can read it. The two
 * permanent deletes (a reference source, a catalog repo) ask no reason at all;
 * a required textarea in front of an irreversible action is friction that
 * teaches nothing.
 *
 * It lives in `components/ui` because both of those callers are outside
 * `components/memory`, and a `components/studio/` → `components/memory/` import
 * is the wrong edge.
 *
 * Same contract as lore-eden's `ConfirmDialog`: focus trapped and returned,
 * Escape and the backdrop dismiss only while nothing is in flight, and a
 * required reason is required — whitespace does not count.
 *
 * The two dismiss CONTROLS — Cancel and the close icon — stay usable while the
 * confirm is in flight, which is the whole of what that contract holds back:
 * Escape and a backdrop click are dismissals a person makes by accident, and a
 * button they press is not. Disabling them left an operator with a dialog they
 * could only wait on, and a request that outlives the dialog either way.
 */

import { useState, type ReactNode } from "react";

import { IconCloseButton } from "../IconCloseButton";
import { Button } from "./Button";
import { Textarea } from "./Textarea";
import { ModalShell } from "./ModalShell";

export function ConfirmDialog({
  open,
  eyebrow = "Learning",
  title,
  subtitle,
  description,
  confirmLabel,
  reasonLabel,
  danger = false,
  isSaving,
  confirmBlocked = false,
  errorText,
  pendingLabel = "Saving…",
  onClose,
  onConfirm,
  children,
}: {
  open: boolean;
  eyebrow?: string;
  title: string;
  subtitle?: string;
  description: ReactNode;
  confirmLabel: string;
  /** Label for the reason field. Omit for an action that records none. */
  reasonLabel?: string;
  danger?: boolean;
  isSaving: boolean;
  /** Holds the confirm button disabled for a reason of the caller's (an empty field). */
  confirmBlocked?: boolean;
  /**
   * Why the last attempt failed, shown inline under the description.
   *
   * Inline rather than a toast-and-close: closing the dialog discards the only
   * place the reason was shown, and the operator has nowhere to retry from.
   * An empty or absent string renders nothing — a `role="alert"` with no text
   * is a live region announcing nothing.
   */
  errorText?: string | null;
  /** What the in-flight confirm reads. "Saving" is the wrong verb for a delete. */
  pendingLabel?: string;
  onClose: () => void;
  /** The trimmed reason, or "" when none is asked for. */
  onConfirm: (reason: string) => void;
  /** Extra controls between the description and the reason (e.g. a choice). */
  children?: ReactNode;
}) {
  const [reason, setReason] = useState("");
  if (!open) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return <ModalShell open={false} onDismiss={undefined} labelledBy="confirm-dialog-title">{null}</ModalShell>;
  }

  const trimmed = reason.trim();
  const blocked = isSaving || confirmBlocked || (reasonLabel !== undefined && !trimmed);

  return (
    <ModalShell open onDismiss={isSaving ? undefined : onClose} labelledBy="confirm-dialog-title">
      <div className="modal-header">
        <div>
          <div className="state-label">{eyebrow}</div>
          <h2 id="confirm-dialog-title" className="modal-title">
            {title}
          </h2>
          {subtitle ? <p className="modal-subtitle">{subtitle}</p> : null}
        </div>
        <IconCloseButton onClick={onClose} />
      </div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (!blocked) onConfirm(reasonLabel === undefined ? "" : trimmed);
        }}
      >
        <div className="modal-body">
          <div className="memory-muted">{description}</div>
          {errorText ? (
            <p className="rl-warn" role="alert">
              {errorText}
            </p>
          ) : null}
          {children}
          {reasonLabel !== undefined ? (
            <label className="memory-field">
              <span>{reasonLabel}</span>
              <Textarea
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                rows={3}
                required
                disabled={isSaving}
              />
            </label>
          ) : null}
        </div>
        <div className="modal-footer">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="plain"
            type="submit"
            className={danger ? "btn-primary memory-danger" : "btn-primary"}
            disabled={blocked}
          >
            {isSaving ? pendingLabel : confirmLabel}
          </Button>
        </div>
      </form>
    </ModalShell>
  );
}
