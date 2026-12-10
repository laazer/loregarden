/**
 * Layout — positions for the grammar's pieces, as plain numbers.
 *
 * THE ONE OPERATOR QUESTION this output serves, in the operator's own words:
 * "is this the same structure I learned last week, and where in it did the new work land?"
 *
 * Everything below follows from that question. A structure only answers it if
 * it keeps its shape as the initiative grows, so APPENDING A PIECE MUST MOVE
 * NOTHING ELSE. That one requirement rules out more than it looks like it does.
 *
 * WHY NOT ONE OF THE FOUR LAYOUT MODULES THIS REPOSITORY ALREADY HAS. Each
 * places a piece from its SIBLINGS, so appending a sibling moves at least one
 * existing piece:
 *   - `memoryMapLayout.ts` — d3-force, seeded in INPUT ORDER. Appending a node
 *     re-settles the whole simulation, and two different input orders give two
 *     different drawings of one tree.
 *   - `diskUsage.ts` — a squarified treemap. Every tile's position is a
 *     function of the tiles placed before it; one new tile reflows the row.
 *   - `ganttLayout.ts` — fixed tile geometry over a time axis, which is a
 *     different domain: there is no time axis here.
 *   - `gridLayout.ts` — fixed tile geometry by index, and an index shifts when
 *     anything before it is inserted.
 * None of the four is changed by this ticket.
 *
 * THE PLACEMENT RULE, and the mistake an earlier revision of this module's spec
 * made. "No sibling is consulted" is only the LOCAL half of append stability.
 * An append also changes the VOLUME of every proper ancestor up to the root, so
 * any positional scale derived from a volume moves every piece in the
 * structure. In four numbers: root R with children A and B, A holding leaf a1
 * and B holding b1, all unestimated, so `rollUpVolume` gives A=1, B=1, R=2. A
 * scale of `sqrt(rootVolume)` puts B's origin at `anchorB * (sqrt(2) - 1)`.
 * Append a2 under A and R becomes 3, so B's origin becomes
 * `anchorB * (sqrt(3) - 1)`. B is neither the appended piece nor an ancestor of
 * it, and it moved. So:
 *
 *   POSITION is a function of the ancestor chain's ANCHORS ONLY, in a nested
 *   frame space whose scale is two module constants. No volume, no sibling, no
 *   child count and no depth limit appears in it.
 *
 *   DRAWN MASS is volume-derived and absolute: a piece's own box is the square
 *   at `position` with side `Math.sqrt(volume)`. Volume therefore sets SIZE and
 *   never POSITION.
 *
 * Because every box's origin is fixed by anchors alone, an ancestor's footprint
 * can only GROW when a descendant is appended, which is what makes AC-2's
 * containment property true by construction rather than by arithmetic luck.
 *
 * THE ONE EXCEPTION TO APPEND STABILITY is a SUPPORTING edge. A selected
 * supporting dependency shifts the pieces downstream of it inside its own
 * assembly, which is the whole point of "only supporting dependencies change
 * geometry". AC-2's properties are therefore asserted with `supporting: []`,
 * which is also the shipping configuration: `supporting` defaults to empty, so
 * `layoutConstruction(grammar)` is pure containment geometry. The exception is
 * named here rather than left for a reviewer to find as a contradiction.
 *
 * NAMED CONSUMERS, one row per emitted field. A field with no named consumer is
 * not emitted, which is why there is no `drawOrder`, no `height`, no colour and
 * no duration here:
 *   pieces        -> -2896 paints and orders its DOM controls, back to front
 *   byKey         -> -2896 joins a placement to its grammar piece;
 *                    -2899/-2900 diff two blueprints by key
 *   rootBounds    -> -2896 the structure's frame; the UX-4 and UX-6 tests
 *   bounds        -> -2896 fits the panel; the UX-3 aspect test
 *   hiddenKeys    -> -2897 knows what a collapsed assembly is hiding
 *   floatingKeys  -> -2896 lists them by name, the standing obligation
 *                    `index.ts` already places on its consumers
 *   overlaps      -> -2896 lists pieces drawn under others; the UX-5 count test
 *   pieceKey      -> -2896 identity and accessible name
 *   position      -> -2896 places one focusable control per piece;
 *                    -2899/-2900 diff. It is the ORIGIN of the own box, so the
 *                    own box is recoverable from `position` plus the grammar's
 *                    volume and the footprint fold can be asserted exactly
 *   footprint     -> -2896 hit area; -2897 expansion target; -2899/-2900 diff
 *   supportLayer  -> -2895 turns a layer into height; the AC-4 test
 *   collapsed     -> -2896 draws the collapsed marker; -2897 toggles it
 *
 * The back-to-front order is carried by the `pieces` ARRAY rather than by a
 * per-piece ordinal, because an ordinal shifts for existing pieces on append
 * and would read as instability even though only position and footprint are
 * constrained.
 *
 * Height is not emitted: height must not imply foundation unless it comes from
 * dependencies, which is lg-construction-view-2895's decision. This module
 * emits the LAYER and stops.
 */
import type { ConstructionArchetype } from "./archetype";
import { fnv1a32 } from "./color";
import type { ConstructionGrammarResult } from "./grammar";
import type { SupportingEdge } from "./supporting";

/** The root frame's side, and the unit every emitted number is measured in. */
const FRAME_SIDE = 16;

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
 * outright: the child count changes on append, which is the defect the whole
 * rule above exists to avoid.
 *
 * A per-level shrink is the recursion itself, not a depth limit, so depth 3 —
 * where 8 of 580 live pieces sit — and depth 6 are the same code path.
 */
const FRAME_SHRINK = 0.5;

/** One supporting layer's shift, as a fraction of the piece's own frame side. */
const SUPPORT_STEP = 0.25;

/** The gap between the root frame's far edge and the floating strip. */
const FLOAT_GAP = 1;

/**
 * The salt that makes the second anchor axis independent of the first.
 *
 * Two draws from one hash of one key would put every piece on a diagonal.
 */
const ANCHOR_SALT = "\0v";

/** 2^32, as a literal rather than an exponentiation, which is not reproducible. */
const UINT32_SPAN = 4294967296;

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PiecePlacement {
  pieceKey: string;
  /** The ORIGIN of the piece's own box, whose side is `sqrt(volume)`. */
  position: { x: number; y: number };
  footprint: Box;
  supportLayer: number;
  collapsed: boolean;
}

export interface ConstructionLayoutOptions {
  /**
   * Edges `selectSupporting` admitted. Defaults to EMPTY, which is the shipping
   * call: the first structure -2896 draws is pure containment geometry.
   */
  supporting?: readonly SupportingEdge[];
  /** The operator's current detail level. Defaults to EMPTY. */
  collapsedKeys?: readonly string[];
  /**
   * The geometric rule the child frames follow (lg-construction-view-2895).
   *
   * Defaults to `"village"`, which is today's expression byte-for-byte, so
   * `layoutConstruction(grammar)` is unchanged and every existing test in
   * `__tests__/` is the Village case.
   *
   * DECLARED BY THE TEST-DESIGN STAGE AND NOT YET READ. The field exists so
   * AC-1a's tests type-check at the stage boundary; reading it is the implement
   * stage's work, alongside `archetype.ts`'s `childFrame`. Until that lands the
   * option changes no geometry, which is why `archetype.test.ts`'s "draws tower
   * and bridge differently" row and `layoutLiveShape.test.ts`'s per-archetype
   * literals are red.
   */
  archetype?: ConstructionArchetype;
}

export interface ConstructionLayoutResult {
  /** Back to front: `depth` ascending, then `pieceKey` lexicographic. */
  pieces: PiecePlacement[];
  byKey: ReadonlyMap<string, PiecePlacement>;
  /** The union of every non-floating footprint. */
  rootBounds: Box;
  /** The union of everything, the floating strip included. */
  bounds: Box;
  hiddenKeys: string[];
  floatingKeys: string[];
  overlaps: { count: number; pairs: readonly [string, string][] };
}

/** In declaration order, as `grammar.ts`'s `GRAMMAR_PROPERTY_KEYS` is. */
export const PLACEMENT_PROPERTY_KEYS: readonly (keyof PiecePlacement)[] = Object.freeze([
  "pieceKey",
  "position",
  "footprint",
  "supportLayer",
  "collapsed",
] as const);

export const LAYOUT_RESULT_KEYS: readonly (keyof ConstructionLayoutResult)[] = Object.freeze([
  "pieces",
  "byKey",
  "rootBounds",
  "bounds",
  "hiddenKeys",
  "floatingKeys",
  "overlaps",
] as const);

const ZERO_BOX: Box = Object.freeze({ x: 0, y: 0, width: 0, height: 0 });

interface Anchor {
  u: number;
  v: number;
}

/**
 * A piece's anchor in `[0, 1)`, two independent draws from the FNV-1a already
 * in `color.ts`. A pure function of the key alone: no sibling, no volume, no
 * index in the input array.
 */
function anchorOf(pieceKey: string): Anchor {
  return {
    u: fnv1a32(pieceKey) / UINT32_SPAN,
    v: fnv1a32(pieceKey + ANCHOR_SALT) / UINT32_SPAN,
  };
}

/**
 * The floating strip, for every key the grammar floated.
 *
 * Extracted so there is ONE site that places it, and so no path can reach the
 * result without having placed it. The defect this shape makes unreachable: the
 * degenerate-structure answer used to be an early `return` taken BEFORE the
 * strip was placed, so a floating piece alongside an empty structure was named
 * on `floatingKeys` and got no placement at all — `byKey` held no entry and
 * `bounds` was zero-extent. That is UX-4's own failure mode ("never at the
 * origin where it stacks invisibly under it") one step further on: -2896 held a
 * key it had been told to list by name, with no geometry to draw it with, so a
 * transport data defect became invisible rather than unmissable. UX-4's empty
 * half and its floating half are INDEPENDENT claims about the same call, and a
 * result that satisfies one by discarding the other satisfies neither.
 *
 * A piece's offset is its OWN anchor and never its index in the input array,
 * which is what keeps AC-1's shuffle byte-identical and what gives two floating
 * pieces two different positions.
 */
function placeFloatingStrip(grammar: ConstructionGrammarResult): {
  keys: string[];
  positionOf: Map<string, { x: number; y: number }>;
  ownBoxOf: Map<string, Box>;
} {
  const keys = [...grammar.floatingKeys].sort(compareKeys);
  const positionOf = new Map<string, { x: number; y: number }>();
  const ownBoxOf = new Map<string, Box>();
  for (const key of keys) {
    const piece = grammar.byKey.get(key);
    if (piece === undefined) continue;
    const anchor = anchorOf(key);
    const side = Math.sqrt(piece.volume);
    const x = FRAME_SIDE + FLOAT_GAP + anchor.u * FRAME_SIDE;
    const y = anchor.v * FRAME_SIDE;
    positionOf.set(key, { x, y });
    ownBoxOf.set(key, { x, y, width: side, height: side });
  }
  return { keys, positionOf, ownBoxOf };
}

function unionBoxes(boxes: readonly Box[]): Box {
  if (boxes.length === 0) return { ...ZERO_BOX };
  let minX = boxes[0].x;
  let minY = boxes[0].y;
  let maxX = boxes[0].x + boxes[0].width;
  let maxY = boxes[0].y + boxes[0].height;
  for (const box of boxes) {
    minX = Math.min(minX, box.x);
    minY = Math.min(minY, box.y);
    maxX = Math.max(maxX, box.x + box.width);
    maxY = Math.max(maxY, box.y + box.height);
  }
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

function overlapsStrictly(a: Box, b: Box): boolean {
  const width = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
  const height = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
  return width > 0 && height > 0;
}

function compareKeys(a: string, b: string): number {
  if (a === b) return 0;
  return a < b ? -1 : 1;
}

/**
 * The longest path to each piece in its own assembly's supporting DAG.
 *
 * The LONGEST, so a diamond does not report the short way round. Computed by
 * relaxing over the edges until nothing changes, which needs no topological
 * order and so reads nothing from the order the edge list arrived in;
 * `selectSupporting` has already refused anything that would make this
 * non-terminating by closing a cycle.
 */
function supportLayers(supporting: readonly SupportingEdge[]): Map<string, number> {
  const layers = new Map<string, number>();
  if (supporting.length === 0) return layers;
  for (const edge of supporting) {
    layers.set(edge.prerequisiteKey, layers.get(edge.prerequisiteKey) ?? 0);
    layers.set(edge.dependentKey, layers.get(edge.dependentKey) ?? 0);
  }
  for (let pass = 0; pass <= supporting.length; pass += 1) {
    let changed = false;
    for (const edge of supporting) {
      const candidate = (layers.get(edge.prerequisiteKey) ?? 0) + 1;
      if (candidate > (layers.get(edge.dependentKey) ?? 0)) {
        layers.set(edge.dependentKey, candidate);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return layers;
}

/**
 * Positions for the grammar's pieces, deterministically and from stable piece
 * identity.
 *
 * Pure in `grammar` and `options`: it reads both, mutates neither, holds no
 * state between calls and never reads a clock or a random source.
 */
export function layoutConstruction(
  grammar: ConstructionGrammarResult,
  options: ConstructionLayoutOptions = {},
): ConstructionLayoutResult {
  const supporting = options.supporting ?? [];
  const collapsedKeys = options.collapsedKeys ?? [];

  // NO EARLY RETURN, for any degenerate input. The empty piece set, the
  // childless root and the set in which every piece floats all fall through to
  // the single assembly at the end of this function. An early return for a
  // degenerate STRUCTURE is exactly what dropped the floating strip, because
  // the strip is placed further down the function than the degeneracy was
  // detected. What a degenerate structure suppresses is the STRUCTURAL half
  // only, and it suppresses it by emptying `placedStructural` rather than by
  // leaving the function.

  // A piece is laid out in the nested frame space when it is not floating and
  // its parent chain is intact. A piece whose parent is absent, or is itself
  // floating, is a FRAME ROOT: it takes the root frame rather than inheriting a
  // frame that does not exist. That keeps the function total when the root
  // could not be resolved, which is a data defect to report rather than an
  // exception to throw.
  const structural = grammar.pieces.filter((piece) => !piece.floating);
  const structuralKeys = new Set(structural.map((piece) => piece.pieceKey));
  const layoutParentOf = new Map<string, string | null>();
  for (const piece of structural) {
    const parentKey = piece.parentKey;
    layoutParentOf.set(
      piece.pieceKey,
      parentKey !== null && structuralKeys.has(parentKey) ? parentKey : null,
    );
  }

  const childrenOf = new Map<string, string[]>();
  for (const piece of structural) {
    const parentKey = layoutParentOf.get(piece.pieceKey) ?? null;
    if (parentKey === null) continue;
    const bucket = childrenOf.get(parentKey) ?? [];
    bucket.push(piece.pieceKey);
    childrenOf.set(parentKey, bucket);
  }

  // UX-4 — a root with no children is the EMPTY state, not a one-brick
  // structure: `init-pre-tinkercg-3` is 1 of 7 live initiatives and has 0
  // subtree pieces, so -2896 draws its own empty state instead of a blank pane.
  // An empty piece set reaches the same answer by the same arithmetic, with no
  // branch of its own: no structural piece means no frame root, no footprint,
  // and a zero-extent `rootBounds` out of `unionBoxes([])`.
  //
  // The flag suppresses the STRUCTURAL half and nothing else. A set in which
  // every piece floats is degenerate here too — `structural` is empty, so there
  // is no root under any reading, which is not "a root with no children" — and
  // its floating pieces are still placed. That is the whole reason this is a
  // flag and not a return.
  const structureIsDegenerate = structural.length <= 1 && childrenOf.size === 0;
  const placedStructural = structureIsDegenerate ? [] : structural;
  const frameRoots = placedStructural
    .filter((piece) => (layoutParentOf.get(piece.pieceKey) ?? null) === null)
    .map((piece) => piece.pieceKey)
    .sort(compareKeys);

  const layers = supportLayers(supporting);
  const positionOf = new Map<string, { x: number; y: number }>();
  const ownBoxOf = new Map<string, Box>();

  // Top-down over the frames. Iterative rather than recursive, so a deep tree
  // degrades by nesting rather than by exhausting the stack — UX-6's depth 4
  // and beyond are the same code path as live data's depth 3.
  const stack: { key: string; frameX: number; frameY: number; frameSide: number }[] = [];
  for (const key of frameRoots) {
    stack.push({ key, frameX: 0, frameY: 0, frameSide: FRAME_SIDE });
  }
  while (stack.length > 0) {
    const frame = stack.pop();
    if (frame === undefined) continue;
    const piece = grammar.byKey.get(frame.key);
    const side = Math.sqrt(piece?.volume ?? 0);
    // The support shift, clamped into the piece's own frame so UX-6's
    // containment still holds with supporting edges in play. A layer that was
    // emitted and then multiplied by a zero step would change no geometry at
    // all, which AC-4 forbids.
    const layer = layers.get(frame.key) ?? 0;
    const shift = layer * SUPPORT_STEP * frame.frameSide;
    const x = frame.frameX;
    const y = frame.frameY + Math.min(shift, frame.frameSide);
    positionOf.set(frame.key, { x, y });
    ownBoxOf.set(frame.key, { x, y, width: side, height: side });

    const childSide = frame.frameSide * FRAME_SHRINK;
    const span = frame.frameSide - childSide;
    for (const childKey of childrenOf.get(frame.key) ?? []) {
      const anchor = anchorOf(childKey);
      stack.push({
        key: childKey,
        frameX: x + anchor.u * span,
        frameY: y + anchor.v * span,
        frameSide: childSide,
      });
    }
  }

  // UX-4's floating half, placed by the one function that places it. The
  // guarantee it carries, and the volume at which that guarantee stops holding:
  //
  // UX-4 says a floating box "cannot overlap `rootBounds` at any volume the
  // strip is sized for" and names no such volume. It is 289: the strip's near
  // edge is `FRAME_SIDE + FLOAT_GAP` = 17 and the root's own box is the square
  // of side `sqrt(volume)`, so the structure reaches the strip at a counted
  // volume of 17^2. The largest live initiative carries 262, which is 27
  // counted leaves of headroom — about 10% — on a number that grows every time
  // a ticket is filed. Published as a number by `layoutEdges.test.ts`'s "keeps
  // the floating strip clear of the structure, with the margin named", so a
  // growing initiative trips a test rather than a drawing nobody is looking at.
  // 0 of 580 live subtree pieces float today, so the crossing has no symptom on
  // the surface.
  // ceiling: 289 counted leaves, at which the root's own box reaches the floating strip's near edge (live 262) — upgrade: scale the strip's offset off the root's own box side instead of FRAME_SIDE, which is a change to geometry -2896 renders and so belongs with a measurement rather than here
  const floating = placeFloatingStrip(grammar);
  const floatingKeys = floating.keys;
  for (const [key, position] of floating.positionOf) positionOf.set(key, position);
  for (const [key, box] of floating.ownBoxOf) ownBoxOf.set(key, box);

  // Bottom-up, mirroring `rollUpVolume`: a piece's footprint is its own box
  // unioned with its COUNTED children's footprints, an abandoned child excluded
  // by the same rule `volume.ts` already uses. A childless piece's footprint is
  // its own box. Deepest first, so a child is always folded before its parent.
  const byDepthThenKey = [...placedStructural].sort(
    (a, b) => a.depth - b.depth || compareKeys(a.pieceKey, b.pieceKey),
  );
  const footprintOf = new Map<string, Box>();
  for (let i = byDepthThenKey.length - 1; i >= 0; i -= 1) {
    const piece = byDepthThenKey[i];
    const boxes: Box[] = [ownBoxOf.get(piece.pieceKey) ?? { ...ZERO_BOX }];
    for (const childKey of childrenOf.get(piece.pieceKey) ?? []) {
      if (grammar.byKey.get(childKey)?.abandoned === true) continue;
      const childFootprint = footprintOf.get(childKey);
      if (childFootprint !== undefined) boxes.push(childFootprint);
    }
    footprintOf.set(piece.pieceKey, unionBoxes(boxes));
  }
  for (const key of floatingKeys) {
    footprintOf.set(key, ownBoxOf.get(key) ?? { ...ZERO_BOX });
  }

  // `rootBounds` is the union of every NON-FLOATING footprint, and `bounds`
  // widens it to the floating strip. Both are read off the uncollapsed fold, so
  // collapsing a key — including the root — changes what is DRAWN and never the
  // structure's own extent.
  //
  // `bounds` is the union of the emitted FOOTPRINTS, not of `rootBounds` with
  // the strip. The two are identical whenever a structure was placed, because
  // `rootBounds` IS the union of those same structural footprints. They differ
  // in exactly the case this round fixed: with a degenerate structure
  // `rootBounds` is a zero-extent box AT THE ORIGIN, and folding that box in
  // would stretch `bounds` from the origin out to the strip — reporting a
  // 17-wide panel for a drawing that holds one floating leaf. What UX-4 wants
  // there is the strip's own extent.
  const structuralFootprints = placedStructural.map(
    (piece) => footprintOf.get(piece.pieceKey) ?? { ...ZERO_BOX },
  );
  const floatingFootprints = floatingKeys.map(
    (key) => footprintOf.get(key) ?? { ...ZERO_BOX },
  );
  const rootBounds = unionBoxes(structuralFootprints);
  const bounds = unionBoxes([...structuralFootprints, ...floatingFootprints]);

  // The detail level. A collapsed piece keeps the footprint it has when
  // `collapsedKeys` is empty; its descendants are omitted from `pieces` and
  // listed on `hiddenKeys`, never silently dropped. A key naming no piece, or
  // naming a leaf, hides nothing and does not throw: an operator's stale detail
  // level outliving the piece it named is the ordinary case.
  const collapsed = new Set(collapsedKeys);
  const hidden = new Set<string>();
  for (const key of [...collapsed].sort(compareKeys)) {
    const descendants = [...(childrenOf.get(key) ?? [])];
    while (descendants.length > 0) {
      const next = descendants.pop();
      if (next === undefined || hidden.has(next)) continue;
      hidden.add(next);
      descendants.push(...(childrenOf.get(next) ?? []));
    }
  }

  const emitted = [...byDepthThenKey, ...floatingKeys.flatMap((key) => {
    const piece = grammar.byKey.get(key);
    return piece === undefined ? [] : [piece];
  })]
    .filter((piece) => !hidden.has(piece.pieceKey))
    .sort((a, b) => a.depth - b.depth || compareKeys(a.pieceKey, b.pieceKey));

  const pieces: PiecePlacement[] = emitted.map((piece) => ({
    pieceKey: piece.pieceKey,
    position: positionOf.get(piece.pieceKey) ?? { x: 0, y: 0 },
    footprint: footprintOf.get(piece.pieceKey) ?? { ...ZERO_BOX },
    supportLayer: layers.get(piece.pieceKey) ?? 0,
    collapsed: collapsed.has(piece.pieceKey),
  }));
  const byKey = new Map(pieces.map((placement) => [placement.pieceKey, placement]));

  // UX-5 — OVERLAP IS REPORTED, NOT RESOLVED. Because a position stable under
  // append cannot be a function of a piece's siblings, two footprints can
  // overlap; moving one to avoid the other IS the defect AC-2 forbids, so the
  // collisions are emitted instead of being quietly fixed.
  //
  // Ancestor/descendant pairs do not arise: the reported set is pieces that
  // SHARE A PARENT, and the footprint fold nests a piece inside its ancestors
  // by construction, so the scope excludes them with no filter needed. Measured
  // rather than assumed — see the note at the grouping below.
  //
  // The reported set is pieces that SHARE A PARENT, which is the set an operator
  // can act on: one assembly's leaves colliding is what -2897's exploded view
  // opens. Cross-assembly overlap is deliberately NOT enumerated. It is a
  // property of the frame space rather than of any two pieces — every assembly
  // frame sits inside one root frame, so the number of overlapping cross-
  // assembly pairs grows with the SQUARE of the piece count (3,725 pairs at 293
  // pieces, ~16x that at 4x the pieces), which would both bury the actionable
  // pairs and make AC-5's linearity oracle unsatisfiable for any implementation.
  // That saturation is disclosed once, by the ceiling marker below, which is
  // what a ceiling is for.
  //
  // At depth 2 a frame of side FRAME_SIDE * FRAME_SHRINK * FRAME_SHRINK = 4
  // admits about 16 non-overlapping unit leaf boxes, so an assembly holding more
  // than ~16 counted leaves overlaps by pigeonhole, and the largest live
  // assembly holds 65: the drawing is knowingly saturated at today's volume.
  //
  // ceiling: ~16 counted leaves per assembly before footprints overlap by pigeonhole (live max 65) — upgrade: lg-construction-view-2897's exploded view, which gives an opened assembly its own frame
  //
  // NEVER a shrink derived from the child count, which would make position
  // sibling-dependent again and reintroduce the AC-2 defect above.
  // No ancestor/descendant filter here, and the reason is a measurement rather
  // than an argument. An earlier revision carried an Euler-tour DFS plus an
  // ancestor predicate at this point, with a comment claiming it removed "~570
  // such pairs" on the live shape. It removed NONE. Under the sibling scope
  // every candidate pair already shares a parent, so neither can be the other's
  // ancestor; two frame roots cannot be either, because a frame root's parent is
  // absent from the structural set and its chain is cut; and a floating piece is
  // in no tour at all. Probed by making the predicate THROW when it returned
  // true and running the whole directory: it fired 0 times across 281 rows,
  // including the 293-piece live shape. Thirty lines that looked load-bearing,
  // asserted a quantity they did not remove, and walked the tree on every call.
  // Nesting is excluded by the SCOPE, not by a filter.

  // THREE kinds of group, not two, and the group key is PREFIXED so none of
  // them can collide with a pieceKey. UX-5 reports the pairs that share a
  // parent and counts two floating pieces as sharing one; it does NOT make the
  // structure's own root a member of that group. "This piece is the top of the
  // structure" and "this piece could not be placed in the structure at all" are
  // two different facts, and pooling them under one sentinel parent (the empty
  // string, say) reports the root as drawn under a floating piece. That mutant
  // is invisible on live data — 0 of 580 live subtree pieces float, and the
  // strip is placed beyond the root frame's far edge — so it would surface only
  // the first time a data defect put a floating piece on screen.
  // The two sentinels carry no `parent:` prefix, so neither can be spelled by
  // any real parent key.
  const FLOATING_GROUP = "floating-strip";
  const FRAME_ROOT_GROUP = "frame-root";
  const siblingGroups = new Map<string, PiecePlacement[]>();
  for (const placement of pieces) {
    if (!layoutParentOf.has(placement.pieceKey)) {
      const floatBucket = siblingGroups.get(FLOATING_GROUP) ?? [];
      floatBucket.push(placement);
      siblingGroups.set(FLOATING_GROUP, floatBucket);
      continue;
    }
    const resolved = layoutParentOf.get(placement.pieceKey) ?? null;
    const parentKey = resolved === null ? FRAME_ROOT_GROUP : `parent:${resolved}`;
    const bucket = siblingGroups.get(parentKey) ?? [];
    bucket.push(placement);
    siblingGroups.set(parentKey, bucket);
  }
  const pairs: [string, string][] = [];
  for (const group of siblingGroups.values()) {
    for (let i = 0; i < group.length; i += 1) {
      for (let j = i + 1; j < group.length; j += 1) {
        const a = group[i];
        const b = group[j];
        if (!overlapsStrictly(a.footprint, b.footprint)) continue;
        pairs.push(
          compareKeys(a.pieceKey, b.pieceKey) < 0
            ? [a.pieceKey, b.pieceKey]
            : [b.pieceKey, a.pieceKey],
        );
      }
    }
  }
  pairs.sort((a, b) => compareKeys(a[0], b[0]) || compareKeys(a[1], b[1]));

  return {
    pieces,
    byKey,
    rootBounds,
    bounds,
    hiddenKeys: [...hidden].sort(compareKeys),
    floatingKeys,
    overlaps: { count: pairs.length, pairs },
  };
}
