import type { StartHold, StartHoldClearAction, StartHoldCode } from "../api/types";

/**
 * The vocabulary of a not-runnable hold, in one place.
 *
 * A hold is derived server-side (`services/runnable_readiness.py`) and reaches
 * the client on `TicketSummary.start_hold`, on `TicketDetail.start_hold`, and
 * inside a `StartWorkOutcome` when a start refuses. Three surfaces render it —
 * the board tile, the ticket's attention strip, and the Start-now toast — so
 * the labels and the ordering live here rather than three times over.
 *
 * A hold is a refusal, never a block (binding decision 4): nothing here maps a
 * code to the tone the strip uses for a failure.
 */

/** AC9: conceptual first, then no_criteria. Never an object-key iteration. */
const CODE_ORDER: StartHoldCode[] = ["conceptual", "no_criteria"];

const CODE_LABELS: Record<StartHoldCode, string> = {
  conceptual: "Conceptual",
  no_criteria: "No criteria",
};

const CLEAR_ACTION_LABELS: Record<StartHoldClearAction, string> = {
  resolve_conceptual: "Resolve conceptual",
  add_criteria: "Add criteria",
};

/** The hold's label for a code, or "" for a code this build does not know. */
export function startHoldCodeLabel(code: StartHoldCode): string {
  return CODE_LABELS[code] ?? "";
}

/** "Add criteria" / "Resolve conceptual" — the control's own name. */
export function clearActionLabel(action: StartHoldClearAction): string {
  return CLEAR_ACTION_LABELS[action] ?? "";
}

/**
 * The rows to render for a hold, in AC9's order, or [] when there is nothing
 * to say.
 *
 * `codes: []` is a server defect — the read model is meant to send `null` for
 * "no hold" — and it renders nothing rather than a labelled row naming no
 * condition. A code with no reason still renders: the label and the clear
 * action are the answer to "what clears this?", and swallowing the row would
 * hide the missing reason too.
 */
export function startHoldRows(
  hold: StartHold | null | undefined,
): { code: StartHoldCode; label: string; reason: string }[] {
  if (!hold) return [];
  const held = new Set(hold.codes ?? []);
  return CODE_ORDER.filter((code) => held.has(code)).map((code) => ({
    code,
    label: CODE_LABELS[code],
    reason: hold.reasons?.[code] ?? "",
  }));
}
