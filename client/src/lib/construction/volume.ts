// Volume: drawn mass, and the basis that says whether the mass is evidenced.
import type { ConstructionPiece } from "./pieceInput";

/** One cycle. The named default for a piece with no estimate. */
export const UNESTIMATED_VOLUME = 1;

export type VolumeBasis = "estimated" | "unestimated" | "mixed";

/** The three fields own volume is allowed to read. Nothing structural. */
export type OwnVolumeFields = Pick<
  ConstructionPiece,
  "estimateLowCycles" | "estimateHighCycles"
>;

/** True when both bounds are finite, >= 0 and low <= high. */
export function isEstimated(piece: OwnVolumeFields): boolean {
  const low = piece.estimateLowCycles;
  const high = piece.estimateHighCycles;
  if (low === null || high === null) return false;
  if (!Number.isFinite(low) || !Number.isFinite(high)) return false;
  if (low < 0 || high < 0) return false;
  return low <= high;
}

/**
 * The midpoint of the estimate bounds, floored at `UNESTIMATED_VOLUME` so no
 * piece is drawn with zero mass; `UNESTIMATED_VOLUME` when unestimated.
 */
export function ownVolumeOf(piece: OwnVolumeFields): number {
  if (!isEstimated(piece)) return UNESTIMATED_VOLUME;
  const midpoint = ((piece.estimateLowCycles ?? 0) + (piece.estimateHighCycles ?? 0)) / 2;
  return midpoint > UNESTIMATED_VOLUME ? midpoint : UNESTIMATED_VOLUME;
}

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
export function rollUpVolume(
  piece: OwnVolumeFields,
  countedChildren: readonly VolumeRollUp[],
): VolumeRollUp {
  const estimated = isEstimated(piece);
  const own = ownVolumeOf(piece);
  const ownEstimateVolume = estimated ? own : null;

  if (countedChildren.length === 0) {
    return {
      volume: own,
      volumeBasis: estimated ? "estimated" : "unestimated",
      countedLeafCount: 1,
      ownEstimateVolume,
      expanded: false,
    };
  }

  let volume = 0;
  let countedLeafCount = 0;
  let allEstimated = true;
  let allUnestimated = true;
  for (const child of countedChildren) {
    volume += child.volume;
    countedLeafCount += child.countedLeafCount;
    if (child.volumeBasis !== "estimated") allEstimated = false;
    if (child.volumeBasis !== "unestimated") allUnestimated = false;
  }

  const volumeBasis: VolumeBasis = allEstimated
    ? "estimated"
    : allUnestimated
      ? "unestimated"
      : "mixed";
  return { volume, volumeBasis, countedLeafCount, ownEstimateVolume, expanded: true };
}
