// Lifecycle: how far built, derived once, from ticket state and stage progress.
import type { ConstructionPiece } from "./pieceInput";
import type { TicketState } from "../../api/types";

export type PieceLifecycle = "planned" | "started" | "implemented" | "validated";

/** Ascending. The only ordering of lifecycle values. */
export declare const LIFECYCLE_ORDER: readonly ["planned", "started", "implemented", "validated"];

/**
 * Applies to a piece's FILL only. The outline stays at `OUTLINE_OPACITY`, so a
 * structure that is mostly planned keeps its silhouette. No value below 0.45: a
 * planned piece stays legible rather than becoming a ghost.
 */
export declare const LIFECYCLE_FILL_OPACITY: Readonly<Record<PieceLifecycle, number>>;

/** The outline stroke is never dimmed. */
export declare const OUTLINE_OPACITY: 1;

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
export declare const IMPLEMENT_STAGE_KEY: "implement";

/**
 * The floor `state` alone puts under the stage-progress reading. It is what
 * makes the reopened case deterministic — a ticket that ran and was reopened
 * with every stage back at `pending` reports `started`, not `planned`.
 */
export declare const LIFECYCLE_STATE_FLOOR: Readonly<Record<TicketState, PieceLifecycle>>;

/**
 * The later, in `LIFECYCLE_ORDER`, of the stage-progress reading and the state
 * floor. `validated` is reached only through `delivery === "on_base"`: `done` is
 * not landed.
 */
export declare function derivePieceLifecycle(piece: ConstructionPiece): PieceLifecycle;
