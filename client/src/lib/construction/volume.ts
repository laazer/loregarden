// Volume: drawn mass, and the basis that says whether the mass is evidenced.
import type { ConstructionPiece } from "./pieceInput";

/** One cycle. The named default for a piece with no estimate. */
export declare const UNESTIMATED_VOLUME: 1;

export type VolumeBasis = "estimated" | "unestimated" | "mixed";

/** The three fields own volume is allowed to read. Nothing structural. */
export type OwnVolumeFields = Pick<
  ConstructionPiece,
  "estimateLowCycles" | "estimateHighCycles"
>;

/** True when both bounds are finite, >= 0 and low <= high. */
export declare function isEstimated(piece: OwnVolumeFields): boolean;

/**
 * The midpoint of the estimate bounds, floored at `UNESTIMATED_VOLUME` so no
 * piece is drawn with zero mass; `UNESTIMATED_VOLUME` when unestimated.
 */
export declare function ownVolumeOf(piece: OwnVolumeFields): number;

/** The volume facts one piece carries, and the fold's unit. */
export interface VolumeRollUp {
  volume: number;
  volumeBasis: VolumeBasis;
  countedLeafCount: number;
  /** The piece's own estimate midpoint, kept beside the sum; null when unestimated. */
  ownEstimateVolume: number | null;
  expanded: boolean;
}

/**
 * Bottom-up over COUNTED children only (an abandoned child is not counted).
 * With no counted children the piece is treated as a leaf and carries its own
 * mass, rather than summing to zero and vanishing. Volume is never renormalised
 * to the parent's own estimate: scaling children to it would shrink every
 * sibling when one child is discovered, making discovery look like refinement.
 */
export declare function rollUpVolume(
  piece: OwnVolumeFields,
  countedChildren: readonly VolumeRollUp[],
): VolumeRollUp;
