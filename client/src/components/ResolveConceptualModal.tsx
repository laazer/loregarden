import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";

import { api } from "../api/client";
import type { TicketDetail } from "../api/client";
import type { ValidationReference } from "../api/types";
import { ticketPath } from "../lib/appNavigation";
import { describeError, pushToast } from "../state/toastStore";
import { IconCloseButton } from "./IconCloseButton";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";
import { ModalShell } from "./ui/ModalShell";
import { Select } from "./ui/Select";

type ReferenceKind = ValidationReference["kind"];

/** Exactly the two kinds the server accepts; a third would only ever 400. */
const KINDS: { value: ReferenceKind; label: string }[] = [
  { value: "ticket", label: "Ticket" },
  { value: "artifact", label: "Artifact" },
];

function reference(kind: ReferenceKind, id: string): ValidationReference {
  return kind === "ticket" ? { kind, ticket_id: id } : { kind, artifact_id: id };
}

/** "2–5 cycles", or "" when the piece carries no range to sit inside. */
function rangeLabel(ticket: TicketDetail): string {
  const { estimate_low_cycles: low, estimate_high_cycles: high } = ticket;
  if (low === null || low === undefined || high === null || high === undefined) return "";
  return `${low}–${high} cycles`;
}

/**
 * Clearing a piece's conceptual flag — the recorded "resolved" moment.
 *
 * Nobody marks a piece runnable; clearing this flag is the nearest thing there
 * is, and it is refused unless the piece has criteria, identified
 * prerequisites, an estimate inside its own range, and a validation reference
 * showing the approach was tried or built rather than only reasoned. On
 * success the estimate is snapshotted as the piece's baseline, which its actual
 * cycles are then compared against — so this is a write worth one deliberate
 * submit, not an inline toggle.
 *
 * Three fields is a form, and a form opens in a modal: one focus trap, one
 * Escape, one footer. Out of scope, and said so in AC10: a full work-model
 * field editor. The risk parts and the estimate bounds are edited from the
 * ticket's own details, where changing them is the point.
 *
 * Most of what this component does is handle a refusal. Only one of the four
 * conditions is visible in the form, so the server's sentence IS the
 * instruction: it is shown inline and toasted, the typed fields survive, the
 * submit comes back, and Escape still closes.
 */
export function ResolveConceptualModal({
  ticket,
  isOpen,
  onClose,
}: {
  ticket: TicketDetail | null;
  isOpen: boolean;
  onClose: () => void;
}) {
  const fieldId = useId();
  const titleId = `${fieldId}-title`;
  const qc = useQueryClient();
  const [kind, setKind] = useState<ReferenceKind>("ticket");
  const [referenceId, setReferenceId] = useState("");
  const [cycles, setCycles] = useState("");
  const [refusal, setRefusal] = useState("");

  // Read during render, while the dialog has not taken focus yet, so Escape
  // hands the keyboard back to the control that opened this rather than to
  // <body> — from where the next Tab restarts at the top of the document.
  const openerRef = useRef<Element | null>(null);
  if (!isOpen) openerRef.current = null;
  else if (openerRef.current === null) openerRef.current = document.activeElement;

  const dismiss = () => {
    (openerRef.current as HTMLElement | null)?.focus?.();
    onClose();
  };

  const clear = useMutation({
    // Its own toast, with the server's reason: the shared handler names the
    // action and this one names the condition that failed.
    meta: { suppressErrorToast: true },
    mutationFn: (body: {
      is_conceptual: false;
      validation_reference: ValidationReference;
      baseline_estimate_cycles: number;
    }) => api.setTicketConceptual(ticket?.id ?? "", body),
    onSuccess: (fresh) => {
      setRefusal("");
      pushToast({
        tone: "success",
        title: "Conceptual cleared",
        message: `${fresh.external_id || fresh.id} has a baseline estimate and no longer holds.`,
      });
      // Without this the strip and the tile keep showing a hold that is gone,
      // which reads as a refusal that did nothing.
      void qc.invalidateQueries({ queryKey: ["ticket", ticket?.id] });
      dismiss();
    },
    onError: (error) => {
      const reason = describeError(error, "The conceptual flag could not be cleared.");
      setRefusal(reason);
      pushToast({ tone: "error", title: "Clear conceptual", message: reason });
    },
  });

  const baseline = Number(cycles);
  // Guarded here as well as server-side: a round trip to learn the form is
  // empty reads as a broken submit and spends a write transaction.
  const canSubmit =
    referenceId.trim().length > 0 && cycles.trim().length > 0 && Number.isFinite(baseline);

  const submit = () => {
    if (!canSubmit || clear.isPending) return;
    clear.mutate({
      is_conceptual: false,
      validation_reference: reference(kind, referenceId.trim()),
      baseline_estimate_cycles: baseline,
    });
  };

  if (!isOpen || !ticket) {
    return (
      <ModalShell open={false} onDismiss={undefined} labelledBy={titleId}>
        {null}
      </ModalShell>
    );
  }

  const range = rangeLabel(ticket);

  return (
    // Dismissable even after a refusal: a failed save that leaves its pending
    // flag set traps the operator in a dialog they cannot answer.
    <ModalShell open onDismiss={clear.isPending ? undefined : dismiss} labelledBy={titleId}>
      <div className="modal-header">
        <div>
          <h2 id={titleId} className="modal-title">
            Resolve conceptual
          </h2>
          <p className="modal-subtitle">
            {ticket.external_id || ticket.id} — {ticket.title}
          </p>
        </div>
        <IconCloseButton disabled={clear.isPending} onClick={dismiss} />
      </div>

      <div className="modal-body">
        <p className="modal-hint" style={{ marginTop: 0 }}>
          A piece stops being conceptual once the approach was tried or built, not only reasoned.
          Name what shows that, and the estimate to keep as this piece's baseline.
        </p>

        <div className="modal-field">
          <label className="modal-field-label" htmlFor={`${fieldId}-kind`}>Validation reference kind</label>
          <Select
            id={`${fieldId}-kind`}
            value={kind}
            disabled={clear.isPending}
            autoFocus
            onChange={(e) => setKind(e.target.value as ReferenceKind)}
          >
            {KINDS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </Select>
        </div>

        <div className="modal-field">
          <label className="modal-field-label" htmlFor={`${fieldId}-ref`}>Validation reference id</label>
          <Input
            id={`${fieldId}-ref`}
            value={referenceId}
            disabled={clear.isPending}
            onChange={(e) => setReferenceId(e.target.value)}
          />
          <p className="modal-hint">
            {kind === "ticket"
              ? "A done ticket this piece is linked to: a prerequisite, a ticket above or below it in the tree, or a related one. Paste its shareable id or UUID — link it from Linked tickets first if it isn't."
              : "An artifact on this piece that shows what was built."}
          </p>
        </div>

        <div className="modal-field">
          <label className="modal-field-label" htmlFor={`${fieldId}-cycles`}>Baseline estimate (cycles)</label>
          <Input
            id={`${fieldId}-cycles`}
            type="number"
            min={ticket.estimate_low_cycles ?? undefined}
            max={ticket.estimate_high_cycles ?? undefined}
            value={cycles}
            disabled={clear.isPending}
            onChange={(e) => setCycles(e.target.value)}
          />
          {/* The range is per piece, so a form that hides it asks the operator
              to guess and then refuses them. */}
          <p className="modal-hint">
            {range
              ? `Must sit inside this piece's estimate range: ${range}.`
              : "This piece carries no estimate range yet, so the server will refuse a baseline."}
          </p>
        </div>

        {refusal ? (
          <>
            <p className="form-error" role="alert">
              {refusal}
            </p>
            {/* The one control a refusal leads to, and only ever after one: 86%
                of pieces have no admitted done ticket at all, so the operator
                usually has to go and make the link. A new tab, because the
                typed reference id and baseline live in this dialog's state and
                in-app navigation would throw them away — and stacking a second
                dialog on an open one is worse. It names the PIECE, not the id
                that was refused: the stranger's page is the one page that
                cannot help. */}
            <p className="modal-hint" style={{ marginTop: 4 }}>
              <a
                href={ticketPath(ticket.external_id || ticket.id)}
                target="_blank"
                rel="noreferrer"
              >
                Open {ticket.external_id || ticket.id} to link a ticket
              </a>
            </p>
          </>
        ) : null}
      </div>

      <div className="modal-footer">
        <Button variant="secondary" disabled={clear.isPending} onClick={dismiss}>
          Cancel
        </Button>
        <Button variant="primary" disabled={!canSubmit || clear.isPending} onClick={submit}>
          {clear.isPending ? "Clearing…" : "Clear conceptual"}
        </Button>
      </div>
    </ModalShell>
  );
}
