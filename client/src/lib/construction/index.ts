// kept-for: lg-construction-view-2896 - the geometry and grammar its renderer draws from
/**
 * Construction — the grammar (volume, resolution, opacity, outline, colour)
 * and the geometry (position, footprint, bounds) built over it.
 *
 * THE ONE OPERATOR QUESTION every emitted property serves:
 * "where in this initiative is the work still unknown, unbuilt, or abandoned?"
 * unknown -> `resolution`, `volumeBasis`, `fill`; unbuilt -> `lifecycle`,
 * `fillOpacity`; abandoned -> `abandoned`, `held`, `heldReason`.
 *
 * THE ACTION it leads to: every piece carries a stable `pieceKey`, a readable
 * `label` and the `ticketExternalId` that lg-construction-view-2896 turns into
 * its link target, so every drawn piece leads to its ticket and is addressable
 * by a DOM control without reading a canvas. A piece the grammar cannot label
 * or name is emitted with `floating` and a `floatingReason`, never as an
 * anonymous brick.
 *
 * Named consumers: identity and link (`pieceKey`, `ticketExternalId`, `label`)
 * -> -2896; structure and mass (`parentKey`, `assemblyKey`, `depth`, `volume`,
 * `volumeBasis`, `countedLeafCount`, `ownEstimateVolume`, `expanded`) -> -2894
 * geometry and -2896 grouping; drawing (`resolution`, `lifecycle`,
 * `fillOpacity`, `strokeOpacity`, `outline`, `fill`, `colorSlot`, `colorToken`,
 * `scaffold`) -> -2894 and -2896; defects (`abandoned`, `held`, `heldReason`,
 * `floating`, `floatingReason`) -> -2896, which lists them by name.
 *
 * Two standing obligations this module cannot enforce, so its consumers carry
 * them: draw NO colour legend, since 14 direct assemblies against 5 slots
 * cannot form an honest one and the slot is a grouping tint only; and
 * LIST floating pieces by name, since on live data every subtree piece has a
 * parent, so a floating piece is a data defect and dropping it at the origin is
 * how that defect becomes invisible.
 *
 * No `height` anywhere: height never implies foundation unless it comes from
 * dependencies, and -2895 stops at the layer — an archetype's identity is the
 * 2D frame rules in `archetype.ts`. No pixel size, colour value or percentage.
 */
export type {
  ConstructionPiece,
  ConstructionInput,
  ConstructionStage,
  FloatingReason,
} from "./pieceInput";
export { UNLABELED_LABEL } from "./pieceInput";
export type { PieceLifecycle } from "./lifecycle";
export {
  LIFECYCLE_ORDER,
  LIFECYCLE_FILL_OPACITY,
  LIFECYCLE_STATE_FLOOR,
  OUTLINE_OPACITY,
  IMPLEMENT_STAGE_KEY,
  derivePieceLifecycle,
} from "./lifecycle";
export type { VolumeBasis, VolumeRollUp, OwnVolumeFields } from "./volume";
export { UNESTIMATED_VOLUME, isEstimated, ownVolumeOf, rollUpVolume } from "./volume";
export { COLOR_SLOT_TOKENS, colorSlotForAssembly, fnv1a32 } from "./color";
export type {
  ConstructionPieceGrammar,
  ConstructionGrammarResult,
  PieceResolution,
} from "./grammar";
export {
  GRAMMAR_PROPERTY_KEYS,
  HELD_REASON_UNNAMED,
  buildConstructionGrammar,
  resolutionOf,
} from "./grammar";
export type { ConstructionAnchor, ConstructionArchetype, ConstructionFrame } from "./archetype";
export { childFrame } from "./archetype";
export type { Box, PiecePlacement, ConstructionLayoutOptions, ConstructionLayoutResult } from "./layout";
export { PLACEMENT_PROPERTY_KEYS, LAYOUT_RESULT_KEYS, layoutConstruction } from "./layout";
export type {
  ConstructionEdge,
  ConstructionEdgeKind,
  SupportingEdge,
  SupportingRejection,
  SupportingRejectionReason,
  SupportingSelection,
} from "./supporting";
export { SUPPORTING_REJECTION_REASONS, selectSupporting } from "./supporting";
