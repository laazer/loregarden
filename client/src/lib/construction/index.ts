// kept-for: lg-construction-view-2894 - the per-piece volumes and resolution its geometry is derived from
/**
 * Construction grammar — each piece maps to volume, resolution, opacity,
 * outline and colour from its own fields.
 *
 * THE ONE OPERATOR QUESTION every emitted property serves:
 * "where in this initiative is the work still unknown, unbuilt, or abandoned?"
 *   - unknown  -> `resolution`, `volumeBasis`, `fill`
 *   - unbuilt  -> `lifecycle`, `fillOpacity`
 *   - abandoned -> `abandoned`, `held`, `heldReason`
 *
 * THE ACTION it leads to: every piece carries a stable `pieceKey`, a
 * human-readable `label` and the `ticketExternalId` that
 * lg-construction-view-2896 turns into its link target — so every drawn piece
 * leads to its ticket and is addressable by a DOM control without reading a
 * canvas. A piece the grammar cannot label or name is emitted with `floating`
 * and a `floatingReason`, never as an anonymous brick.
 *
 * Named consumers, one row per emitted property:
 *   pieceKey, ticketExternalId, label      -> -2896 identity, link, accessible name
 *   parentKey, assemblyKey, depth          -> -2894 nesting and grouping; -2896 group list
 *   volume, volumeBasis, countedLeafCount  -> -2894 drawn mass and fill; -2896 why it is hatched
 *   ownEstimateVolume, expanded            -> -2896 the parent's own number; -2894 append vs split
 *   resolution, lifecycle                  -> -2896 where the work is unknown and unbuilt
 *   fillOpacity, strokeOpacity, outline, fill, colorSlot, colorToken -> -2894 drawing
 *   scaffold                               -> -2894 scaffolding is drawn differently; -2896
 *   abandoned, held, heldReason            -> -2896 where it is abandoned or held
 *   floating, floatingReason               -> -2896 lists them by name
 *
 * Two standing obligations this module cannot enforce, so its consumers carry them:
 *   1. Draw NO colour legend. 14 direct assemblies against 5 slots cannot form
 *      an honest legend; the slot is a grouping tint only.
 *   2. LIST floating pieces by name. On live data every subtree piece has a
 *      parent, so a floating piece is a data defect — dropping it at the origin
 *      is how that defect becomes invisible.
 *
 * This module emits no `height` (height never implies foundation unless it comes
 * from dependencies — lg-construction-view-2895's work), no coordinate, no size
 * in pixels, and no single combined completion percentage.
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
export { COLOR_SLOT_TOKENS, colorSlotForAssembly } from "./color";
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
