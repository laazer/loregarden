// kept-for: lg-construction-view-2895 - the three frame rules its AC-1a tests pin
/**
 * PLACEHOLDER, written by the test-design stage. NOT the implementation.
 *
 * `childFrame` is AC-1a's deliverable and belongs to the implement stage. This
 * file exists only so the tree TYPE-CHECKS: `client-typecheck.sh` runs on every
 * stage boundary over `tsconfig.app.json`, whose `include` is `["src"]`, so a
 * test importing a module that does not exist yet turns that gate red and the
 * failure routes back to the stage that wrote the test. A test-first stage
 * therefore cannot both write AC-1a's tests and leave a green boundary unless
 * the symbols those tests name exist.
 *
 * So the signature is real and the body refuses. Every geometry row in
 * `__tests__/archetype.test.ts` fails on this throw, which is the failure
 * test-design wants to hand over: the behaviour is not built yet.
 *
 * THE IMPLEMENT STAGE REPLACES THIS WHOLE BODY. With
 * `childSide = parent.side * FRAME_SHRINK` and `span = parent.side - childSide`,
 * the three branches are exactly:
 *
 *   village  (x + u*span,                 y + v*span)   today's expression
 *   tower    (x + u*span,                 y + span)     the parent's bottom edge
 *   bridge   (x + (u < 0.5 ? 0 : span),   y + v*span)   two banks, by the anchor
 *
 * each returning `side = childSide`. NO `depth` parameter: none of the three
 * needs one (Tower's step comes from the nesting itself, Bridge's banks from
 * the child's own anchor), and an unused parameter is one a reviewer has to ask
 * about. The single expression it replaces is in `layout.ts`'s top-down frame
 * walk, which is also where `FRAME_SHRINK` lives.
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

export function childFrame(
  _parent: ConstructionFrame,
  _anchor: ConstructionAnchor,
  _archetype: ConstructionArchetype,
): ConstructionFrame {
  throw new Error(
    "lg-construction-view-2895: childFrame is not implemented yet — the test-design " +
      "stage left this placeholder so the tree type-checks; the implement stage " +
      "replaces it with the three frame rules in this module's docstring",
  );
}
