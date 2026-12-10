/**
 * The shape a refused source delete arrives in, and how to read it off the error.
 *
 * `DELETE /api/reference-library/{source_id}` answers
 * `{"detail": "<sentence>", "reading_pass": {...}}` when a pass of the source is
 * still dispatched. The sentence is what the modal shows; the structured half
 * is what says the failure is a *refusal* rather than a fault, so the confirm
 * re-enables and the operator can retry once the pass finishes. It rides on
 * `ApiError.payload`, so reading it costs no second request.
 *
 * Mirrors `components/studio/agentDeleteRefusal.ts`, which does the same for
 * `DELETE /api/studio/agents/{slug}` — the precedent this endpoint follows.
 *
 * Keyed on the body carrying a `reading_pass` object rather than on the status:
 * the status a refusal rides on is the server's to choose, and a parse keyed on
 * 409 would go quietly blind the day it changes. Every other delete failure —
 * a 500, a dropped connection, the 404 of a source somebody else deleted, an
 * ordinary 409 over a concurrent write — carries no `reading_pass` at all, and
 * this returns `null` for each of them so the caller sends it to `describeError`
 * instead. A note saying "a pass is being read now" over one of those states a
 * reason that is not true.
 */

/** The pass that blocks the delete, as the route reports it. */
export interface ReadingPass {
  id: string;
  ordinal: number;
  /** The ticket carrying the pass's agent run; "" when the pass has none. */
  carrier_ticket_external_id: string;
  dispatched_at: string;
  /** How long it has been dispatched, in words ("3 hours"). */
  dispatched_age: string;
}

export interface SourceDeleteRefusal {
  detail: string;
  reading_pass: ReadingPass;
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function readSourceDeleteRefusal(error: unknown): SourceDeleteRefusal | null {
  const body = (error as { payload?: unknown } | null | undefined)?.payload as
    | { detail?: unknown; reading_pass?: unknown }
    | null
    | undefined;
  if (!body || typeof body !== "object") return null;
  const pass = body.reading_pass;
  // An array is an object to `typeof`, and a truthy non-object would build a
  // refusal whose every field reads `undefined` at an operator mid-delete.
  if (!pass || typeof pass !== "object" || Array.isArray(pass)) return null;
  const fields = pass as Partial<Record<keyof ReadingPass, unknown>>;
  const detail = text(body.detail).trim();
  return {
    detail: detail || "This source cannot be deleted while a pass of it is being read.",
    reading_pass: {
      id: text(fields.id),
      ordinal: typeof fields.ordinal === "number" ? fields.ordinal : 0,
      carrier_ticket_external_id: text(fields.carrier_ticket_external_id),
      dispatched_at: text(fields.dispatched_at),
      dispatched_age: text(fields.dispatched_age),
    },
  };
}
