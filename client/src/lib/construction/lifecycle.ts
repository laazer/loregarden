// Lifecycle: how far built, derived once, from ticket state and stage progress.
import type { ConstructionPiece } from "./pieceInput";
import type { TicketState } from "../../api/types";

export type PieceLifecycle = "planned" | "started" | "implemented" | "validated";

/** Ascending. The only ordering of lifecycle values. */
export const LIFECYCLE_ORDER = Object.freeze([
  "planned",
  "started",
  "implemented",
  "validated",
] as const);

/**
 * Applies to a piece's FILL only. The outline stays at `OUTLINE_OPACITY`, so a
 * structure that is mostly planned keeps its silhouette. No value below 0.45: a
 * planned piece stays legible rather than becoming a ghost.
 */
export const LIFECYCLE_FILL_OPACITY: Readonly<Record<PieceLifecycle, number>> = Object.freeze({
  planned: 0.45,
  started: 0.65,
  implemented: 0.85,
  validated: 1,
});

/** The outline stroke is never dimmed. */
export const OUTLINE_OPACITY = 1;

/**
 * The stage whose completion means `implemented`. A named constant because
 * workflow stages are per-workspace database rows; the documented fallback is
 * the first stage key containing "implement".
 *
 * ceiling: a workflow with no implement-shaped stage key at all never reaches
 * `implemented` through stage progress and depends on the `done` state floor —
 * upgrade: read the workflow template's implement stage key from the server and
 * pass it on `ConstructionInput`.
 */
export const IMPLEMENT_STAGE_KEY = "implement";

/**
 * The floor `state` alone puts under the stage-progress reading. It is what
 * makes the reopened case deterministic — a ticket that ran and was reopened
 * with every stage back at `pending` reports `started`, not `planned`.
 */
export const LIFECYCLE_STATE_FLOOR: Readonly<Record<TicketState, PieceLifecycle>> = Object.freeze({
  backlog: "planned",
  in_progress: "started",
  blocked: "planned",
  parked: "planned",
  done: "implemented",
  wont_do: "planned",
});

/** The stage-progress reading alone: first match wins. */
function fromStageProgress(piece: ConstructionPiece): PieceLifecycle {
  if (piece.delivery === "on_base") return "validated";
  const implementStage =
    piece.stages.find((stage) => stage.key === IMPLEMENT_STAGE_KEY) ??
    piece.stages.find((stage) => stage.key.includes(IMPLEMENT_STAGE_KEY));
  if (implementStage !== undefined && implementStage.status === "done") return "implemented";
  if (piece.stages.some((stage) => stage.status !== "pending")) return "started";
  return "planned";
}

/**
 * The later, in `LIFECYCLE_ORDER`, of the stage-progress reading and the state
 * floor. `validated` is reached only through `delivery === "on_base"`: `done` is
 * not landed.
 */
export function derivePieceLifecycle(piece: ConstructionPiece): PieceLifecycle {
  const progress = fromStageProgress(piece);
  const floor = LIFECYCLE_STATE_FLOOR[piece.state];
  return LIFECYCLE_ORDER.indexOf(floor) > LIFECYCLE_ORDER.indexOf(progress) ? floor : progress;
}
