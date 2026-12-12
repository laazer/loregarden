/**
 * Archetype — the one geometric rule that turns a parent frame and a child's
 * anchor into that child's frame (lg-construction-view-2895, design §9).
 *
 * An archetype supplies VISUAL IDENTITY and GEOMETRIC RULES only. It carries no
 * project-management meaning: nothing here reads a date, a state, a lane or a
 * forecast, and nothing here may. Which archetype an initiative gets is the
 * server's answer (`services/construction_archetype.py` classifies the
 * dependency shape, `services/archetype_choice.py` freezes it); this module is
 * handed the answer and draws it.
 *
 * `childFrame` is the single expression `layout.ts`'s top-down frame walk used
 * to inline, and the three constraints that make it safe to swap are structural
 * rather than tested-for:
 *
 *   1. it is a function of `(parent, anchor, archetype)` and NOTHING else — no
 *      depth, no sibling, no child count, no volume, no clock;
 *   2. the returned frame is CONTAINED in the parent frame: every origin lies
 *      in `[x, x + span] x [y, y + span]` and `side = parent.side - span`;
 *   3. it is PURE: it mutates neither argument and returns a fresh object, so a
 *      caller that stamps a support shift onto one child's frame cannot move
 *      another.
 *
 * NO `depth` PARAMETER. None of the three rules needs one — Tower's vertical
 * step comes from the nesting itself (16 -> 8 -> 4), Bridge's banks from the
 * child's own anchor — and an unused parameter is one a reviewer has to ask
 * about. A later archetype that needs depth adds it with that archetype.
 */

/** A nested frame: its origin and its side, in the root frame's units. */
export interface ConstructionFrame {
  x: number;
  y: number;
  side: number;
}

/** A child's offset inside its parent frame, as two fractions in [0, 1). */
export interface ConstructionAnchor {
  u: number;
  v: number;
}

/** The three archetypes §12 Phase 2 ships. `village` is today's expression. */
export type ConstructionArchetype = "village" | "tower" | "bridge";

/**
 * A child frame's side, as a fraction of its parent's.
 *
 * 16 is the nearest power of two to `sqrt(262) = 16.186`, the root's own box
 * side at the largest measured live volume, so the frame space and the mass
 * scale are commensurate: nothing is drawn in a frame orders of magnitude
 * bigger or smaller than its own box. At 0.5 the level-1 frames are 8 against
 * assembly own-box sides of `sqrt(6) = 2.449` to `sqrt(65) = 8.062`, and the
 * level-2 frames are 4 against a leaf own-box side of 1.
 *
 * Rejected: a shrink near 1, where one assembly's children spread across the
 * whole root frame so cross-assembly overlap dominates and the drawing stops
 * reading as containment; and a shrink near 0, where frames fall below the leaf
 * box side within three levels so every box dwarfs its frame and the anchors
 * stop separating anything. A shrink derived from the CHILD COUNT is rejected
 * outright: the child count changes on append, which is the defect the stability
 * rule exists to avoid.
 *
 * A per-level shrink is the recursion itself, not a depth limit, so depth 3 —
 * where 8 of 580 live pieces sit — and depth 6 are the same code path.
 *
 * It lives HERE rather than in `layout.ts` because it is half of the frame rule
 * the three branches below share: the shrink fixes the child's side, and the
 * archetype spends the span the shrink leaves over. `layout.ts` imports it.
 */
export const FRAME_SHRINK = 0.5;

/**
 * The child frame `archetype` puts at `anchor` inside `parent`.
 *
 * With `side = parent.side * FRAME_SHRINK` and `span = parent.side - side`:
 *
 *   village  (x + u*span,                 y + v*span)   today's expression
 *   tower    (x + u*span,                 y + span)     the parent's bottom edge
 *   bridge   (x + (u < 0.5 ? 0 : span),   y + v*span)   two banks, by the anchor
 *
 * VILLAGE is byte-for-byte what `layout.ts` drew before archetypes existed, so
 * it is the default and every pre-existing construction test is the Village
 * case. Relatively independent assemblies, each spread by its own anchor.
 *
 * TOWER puts every child on the parent frame's bottom edge, so depth reads as a
 * vertical step; the horizontal offset still comes from the child's own anchor,
 * which is what keeps siblings apart within the layer.
 *
 * BRIDGE picks one of two banks by the child's own anchor, `u < 0.5` being the
 * near one. The convergence target is the frame root, not a flagged piece:
 * `ConstructionPiece` carries no `isIntegrationPoint` field, and that transport
 * is lg-construction-view-2896's.
 *
 * An unrecognised archetype THROWS rather than falling back to Village. The
 * option is a closed vocabulary, and a typo that silently draws the default is
 * a drawing nobody asked for that no containment or determinism row would
 * notice.
 */
export function childFrame(
  parent: ConstructionFrame,
  anchor: ConstructionAnchor,
  archetype: ConstructionArchetype,
): ConstructionFrame {
  const side = parent.side * FRAME_SHRINK;
  const span = parent.side - side;
  switch (archetype) {
    case "village":
      return { x: parent.x + anchor.u * span, y: parent.y + anchor.v * span, side };
    case "tower":
      return { x: parent.x + anchor.u * span, y: parent.y + span, side };
    case "bridge":
      return { x: parent.x + (anchor.u < 0.5 ? 0 : span), y: parent.y + anchor.v * span, side };
    default:
      throw new Error(
        `construction: ${String(archetype)} is not one of the archetypes this phase ships — ` +
          "the archetype option takes village, tower or bridge",
      );
  }
}
