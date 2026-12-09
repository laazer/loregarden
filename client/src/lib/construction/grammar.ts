// The grammar itself: one pure function from a piece tree to per-piece visual
// properties. No layout, no geometry, no DOM, no API call, no React.
import type { ConstructionInput, ConstructionPiece, FloatingReason } from "./pieceInput";
import type { PieceLifecycle } from "./lifecycle";
import type { VolumeBasis } from "./volume";

/** Understood-ness of the piece itself. Never a child count, never volume. */
export type PieceResolution = "concept" | "declared" | "defined";

/**
 * Reads `isConceptual` and the piece's OWN estimate bounds and nothing else.
 * The narrow parameter type is the guard: no call site can hand it a tree, so
 * "an assembly with children is more resolved" cannot be added later without
 * changing this signature.
 */
export declare function resolutionOf(
  piece: Pick<ConstructionPiece, "isConceptual" | "estimateLowCycles" | "estimateHighCycles">,
): PieceResolution;

/** Last resort, so a held piece always names why it is held. */
export declare const HELD_REASON_UNNAMED: "Blocked with no reason recorded.";

export interface ConstructionPieceGrammar {
  pieceKey: string;
  ticketExternalId: string;
  label: string;
  parentKey: string | null;
  assemblyKey: string;
  depth: number;
  volume: number;
  volumeBasis: VolumeBasis;
  countedLeafCount: number;
  ownEstimateVolume: number | null;
  expanded: boolean;
  resolution: PieceResolution;
  lifecycle: PieceLifecycle;
  fillOpacity: number;
  strokeOpacity: number;
  outline: "solid" | "dashed";
  fill: "solid" | "hatched";
  colorSlot: number;
  colorToken: string;
  scaffold: boolean;
  abandoned: boolean;
  held: boolean;
  heldReason: string | null;
  floating: boolean;
  floatingReason: FloatingReason | null;
}

/** Every key of `ConstructionPieceGrammar`, in declaration order. */
export declare const GRAMMAR_PROPERTY_KEYS: readonly (keyof ConstructionPieceGrammar)[];

export interface ConstructionGrammarResult {
  pieces: ConstructionPieceGrammar[];
  byKey: ReadonlyMap<string, ConstructionPieceGrammar>;
  floatingKeys: string[];
  rootKey: string | null;
}

/**
 * Total: it throws for no input. An empty piece set returns an empty result,
 * and a piece the grammar cannot classify is RETURNED with `floating` and a
 * reason rather than dropped or thrown on, so no grammar call can land a
 * consumer in an error state.
 */
export declare function buildConstructionGrammar(
  input: ConstructionInput,
): ConstructionGrammarResult;
