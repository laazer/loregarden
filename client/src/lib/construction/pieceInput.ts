// The grammar's declared input.
//
// It is declared HERE rather than taken from `../../api/types` because the piece
// fields reach the client only on `TicketDetail`
// (server/loregarden/models/domain/schemas.py:404-412) — not on `TicketSummary`
// or `TicketTreeNode` — and `WorkKind` is absent from the client's types
// entirely. A grammar written against a tree node type-checks, tests green on a
// fixture, and is wrong on every real row. Widening the transport is
// lg-construction-view-2896's work.
import type { DeliveryState, StageStatus, StartHold, TicketState } from "../../api/types";

/** One stage of a piece's workflow, as much of it as the grammar reads. */
export interface ConstructionStage {
  key: string;
  status: StageStatus;
}

export interface ConstructionPiece {
  /** Stable identity; the ticket UUID in production. */
  pieceKey: string;
  /** e.g. "lg-construction-view-2893"; "" when unknown. */
  ticketExternalId: string;
  /** The ticket title; "" when unknown. */
  label: string;
  /** `pieceKey` of its parent, or null. */
  parentKey: string | null;
  state: TicketState;
  stages: ConstructionStage[];
  /** null when not known. */
  delivery: DeliveryState | null;
  isConceptual: boolean;
  /** "build" | "fix" | "investigate" | "scaffold" | "renovate". */
  kind: string;
  estimateLowCycles: number | null;
  estimateHighCycles: number | null;
  /** "" when none. */
  blockingIssues: string;
  /** From lg-work-model-2853; null for a runnable or non-leaf piece. */
  startHold: StartHold | null;
}

export interface ConstructionInput {
  pieces: ConstructionPiece[];
  /**
   * The piece that is this subtree's root. Passed explicitly rather than
   * inferred from `parentKey === null`: a real initiative subtree's root has a
   * parent outside the handed set, so inferring it would mark the root floating
   * on live data.
   */
  rootKey: string | null;
}

/** Closed: a floating piece names why, and consumers list them by reason. */
export type FloatingReason =
  | "no_parent_in_set"
  | "parent_missing"
  | "cycle"
  | "unlabeled"
  | "no_piece_key";

/** What an unlabeled piece is called, so it is never an anonymous brick. */
export declare const UNLABELED_LABEL: "(unnamed piece)";
