// UX-4, UX-6 and UX-7 — the empty case, the degenerate piece, depth, and the
// shipping call with no second argument.
//
// Every one of these renders on live data today or is a data defect whose
// invisibility is the failure mode: `init-pre-tinkercg-3` is 1 of 7 live
// initiatives and has 0 subtree pieces; 8 of 580 live subtree pieces sit at
// depth 3; 0 of 580 are floating, which is why dropping a floating piece at the
// origin would never be noticed.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { ConstructionGrammarResult, ConstructionPiece } from "../index";
import { buildDeepTree, buildLiveShapeTree, piece } from "./pieceFactory";
import { contains, numbersOf, overlapsStrictly } from "./layoutHelpers";

const ZERO_BOX = { x: 0, y: 0, width: 0, height: 0 };

function layoutOf(pieces: ConstructionPiece[], rootKey: string | null) {
  return layoutConstruction(buildConstructionGrammar({ pieces, rootKey }));
}

describe("the empty case and the degenerate piece (UX-4)", () => {
  it("returns an empty structure for an empty piece set, never NaN and never a throw", () => {
    const laid = layoutOf([], null);
    expect(laid.pieces).toEqual([]);
    expect(laid.byKey.size).toBe(0);
    expect(laid.rootBounds).toEqual(ZERO_BOX);
    expect(laid.bounds).toEqual(ZERO_BOX);
    expect(laid.hiddenKeys).toEqual([]);
    expect(laid.floatingKeys).toEqual([]);
    expect(laid.overlaps).toEqual({ count: 0, pairs: [] });
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
  });

  it("returns an empty structure for a root with no children", () => {
    const pieces = [
      piece({
        pieceKey: "solo",
        label: "Solo",
        ticketExternalId: "init-pre-tinkercg-3",
        parentKey: "outside",
      }),
    ];
    const laid = layoutOf(pieces, "solo");
    expect(laid.pieces).toEqual([]);
    expect(laid.rootBounds).toEqual(ZERO_BOX);
    expect(laid.bounds).toEqual(ZERO_BOX);
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
  });

  // BREAK: the two rows above pass for an implementation that returns the empty
  // structure for EVERY input. One child is the smallest case that must not.
  it("draws a root that has one child, so the empty case is not the only answer", () => {
    const pieces = [
      piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
      piece({ pieceKey: "c", label: "Child", ticketExternalId: "c", parentKey: "r" }),
    ];
    const laid = layoutOf(pieces, "r");
    expect(laid.pieces).toHaveLength(2);
    expect(laid.rootBounds.width).toBeGreaterThan(0);
    expect(laid.rootBounds.height).toBeGreaterThan(0);
    expect(laid.bounds.width).toBeGreaterThan(0);
    expect(contains(laid.bounds, laid.rootBounds)).toBe(true);
  });

  it("places a floating piece outside rootBounds, never at the origin", () => {
    const pieces = [
      piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
      piece({ pieceKey: "c1", label: "C1", ticketExternalId: "c1", parentKey: "r" }),
      piece({ pieceKey: "c2", label: "C2", ticketExternalId: "c2", parentKey: "r" }),
      // Its parent is not in the set, so the grammar floats it.
      piece({ pieceKey: "lost", label: "Lost", ticketExternalId: "lost", parentKey: "gone" }),
    ];
    const grammar = buildConstructionGrammar({ pieces, rootKey: "r" });
    expect(grammar.floatingKeys).toEqual(["lost"]);
    const laid = layoutConstruction(grammar);

    expect(laid.floatingKeys).toEqual(["lost"]);
    const floating = laid.byKey.get("lost");
    expect(floating).toBeDefined();
    const box = floating?.footprint ?? ZERO_BOX;

    // Strictly outside: not merely un-contained, but not overlapping at all.
    // A floating piece half inside the structure is still drawn under it.
    expect(overlapsStrictly(box, laid.rootBounds)).toBe(false);
    expect(contains(laid.rootBounds, box)).toBe(false);
    // Never the origin, which is where the structure's own root sits.
    expect(floating?.position).not.toEqual({ x: 0, y: 0 });

    // `bounds` widens to include it; `rootBounds` does not.
    expect(contains(laid.bounds, box)).toBe(true);
    expect(laid.bounds.width * laid.bounds.height).toBeGreaterThan(
      laid.rootBounds.width * laid.rootBounds.height,
    );
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
  });

  // BREAK: one floating piece can be placed outside by a hardcoded offset. Two
  // must each be outside, and must be distinguishable from each other.
  it("gives two floating pieces two different positions, both outside rootBounds", () => {
    const pieces = [
      piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
      piece({ pieceKey: "c1", label: "C1", ticketExternalId: "c1", parentKey: "r" }),
      piece({ pieceKey: "lost-a", label: "A", ticketExternalId: "la", parentKey: "gone" }),
      piece({ pieceKey: "lost-b", label: "B", ticketExternalId: "lb", parentKey: "gone" }),
    ];
    const laid = layoutOf(pieces, "r");
    expect([...laid.floatingKeys].sort()).toEqual(["lost-a", "lost-b"]);
    const a = laid.byKey.get("lost-a");
    const b = laid.byKey.get("lost-b");
    expect(JSON.stringify(a?.position)).not.toBe(JSON.stringify(b?.position));
    for (const placement of [a, b]) {
      expect(overlapsStrictly(placement?.footprint ?? ZERO_BOX, laid.rootBounds)).toBe(false);
      expect(contains(laid.bounds, placement?.footprint ?? ZERO_BOX)).toBe(true);
    }
  });

  // BREAK: UX-5 reports the pairs that SHARE A PARENT, and says two floating
  // pieces count as sharing one. It does NOT say the structure's own root
  // shares that parent, and it must not: "this piece is the top of the
  // structure" and "this piece could not be placed in the structure at all" are
  // two different facts, and the cheapest implementation of the floating group
  // is a sentinel parent key that a frame root with a null parent also falls
  // into. That mutant is INVISIBLE on live data — 0 of 580 live subtree pieces
  // are floating, and the strip is placed so a floating box cannot reach
  // `rootBounds` — so it survives every row on the UX-3 shape and surfaces the
  // first time a data defect puts a floating piece on screen, as the root
  // listed among the pieces drawn under one another.
  //
  // Driven here with the strip deliberately brought INTO the root's own box, so
  // an overlap exists for the grouping to report if it is going to. The mass is
  // put on the CHILD, not on the root: `rollUpVolume` gives a piece with counted
  // children the SUM of those children and ignores its own estimate, so a root
  // carrying the estimate itself would still be drawn one unit wide. 900 cycles
  // gives the root an own box of side 30, which reaches well past the strip's
  // near edge at `FRAME_SIDE + FLOAT_GAP` = 17.
  it("never pairs the root with a floating piece as if they were siblings", () => {
    const pieces = [
      piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
      piece({
        pieceKey: "c1",
        label: "C1",
        ticketExternalId: "c1",
        parentKey: "r",
        estimateLowCycles: 900,
        estimateHighCycles: 900,
      }),
      piece({ pieceKey: "lost-a", label: "A", ticketExternalId: "la", parentKey: "gone" }),
      piece({ pieceKey: "lost-b", label: "B", ticketExternalId: "lb", parentKey: "gone" }),
    ];
    const grammar = buildConstructionGrammar({ pieces, rootKey: "r" });
    expect([...grammar.floatingKeys].sort()).toEqual(["lost-a", "lost-b"]);
    const laid = layoutConstruction(grammar);

    // Non-vacuity: the root's own box really does reach the floating strip, so
    // a grouping that pooled them would have an overlapping pair to report.
    const rootBox = laid.byKey.get("r")?.footprint ?? ZERO_BOX;
    const strip = laid.byKey.get("lost-a")?.footprint ?? ZERO_BOX;
    expect(overlapsStrictly(rootBox, strip)).toBe(true);

    for (const [a, b] of laid.overlaps.pairs) {
      expect([a, b]).not.toContain("r");
    }
  });

  // BREAK: UX-4 says a floating piece's own box "cannot overlap `rootBounds` at
  // any volume the strip is sized for", and NAMES NO SUCH VOLUME. There is one,
  // it is reachable, and no row anywhere asserted it: the strip's near edge is
  // `FRAME_SIDE + FLOAT_GAP` = 17, the root's own box is the square of side
  // `sqrt(volume)`, so the structure reaches the strip at a counted volume of
  // 17^2 = 289. The largest live initiative carries 262, which is 27 counted
  // leaves of headroom — about 10% — on a number that grows every time a ticket
  // is filed.
  //
  // Nothing would catch the crossing. UX-4's own rows use a four-piece fixture
  // whose volumes are 1, and the UX-3 shape has 0 floating pieces (0 of 580
  // live), so the first floating piece to appear above 289 would be drawn
  // underneath the structure — which is the precise failure UX-4 exists to
  // prevent, and the standing obligation `index.ts` places on its consumers.
  // Asserted as the margin itself, so a growing initiative trips a test with a
  // number in it rather than a drawing nobody is looking at.
  it("keeps the floating strip clear of the structure, with the margin named", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const laid = layoutConstruction(grammar);

    // The strip's near edge, recomputed from the emitted geometry rather than
    // from the module's constants, by placing one floating piece beside the
    // same structure and reading where it landed.
    const withFloating = buildConstructionGrammar({
      pieces: [
        ...tree.pieces,
        piece({ pieceKey: "lost", label: "Lost", ticketExternalId: "lost", parentKey: "gone" }),
      ],
      rootKey: tree.rootKey,
    });
    const laidWithFloating = layoutConstruction(withFloating);
    expect(laidWithFloating.floatingKeys).toEqual(["lost"]);
    const stripBox = laidWithFloating.byKey.get("lost")?.footprint ?? ZERO_BOX;

    // The guarantee, on the live shape: strictly clear, not merely outside.
    expect(overlapsStrictly(stripBox, laidWithFloating.rootBounds)).toBe(false);

    // And the margin it holds by. `rootBounds` is 16.1864 wide at a counted
    // volume of 262; the strip begins at 17. The headroom is the quantity this
    // row exists to publish: when it reaches zero the strip is no longer beside
    // the structure, it is inside it.
    const nearEdge = 17;
    expect(laid.rootBounds.width).toBeLessThan(nearEdge);
    expect(laid.rootBounds.width).toBeCloseTo(Math.sqrt(262), 6);
    const headroomInCountedLeaves = nearEdge * nearEdge - laid.rootBounds.width ** 2;
    expect(headroomInCountedLeaves).toBeCloseTo(27, 6);
    expect(headroomInCountedLeaves).toBeGreaterThan(0);
  });

  // BREAK: a root that could not be resolved collapses the grammar to one
  // assembly. The layout must still be total — it is a data defect to report,
  // not an exception to throw.
  // BREAK: the structure being empty must not take the floating strip with it.
  // A root whose only child is floating (`parent_missing`, the ordinary
  // transport defect) is NOT "a root with no children": the piece set is not
  // empty and a floating piece exists, so UX-4's floating half still applies —
  // it must carry a position in the strip and widen `bounds`, or -2896 has a
  // name on `floatingKeys` and no geometry to draw it with, which is the
  // invisibility UX-4 exists to prevent one step further on than the origin.
  it("places the floating piece even when the structure itself is empty", () => {
    const pieces = [
      piece({ pieceKey: "r", label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
      // Its parent is not in the set, so the grammar floats it.
      piece({ pieceKey: "lost", label: "Lost", ticketExternalId: "lost", parentKey: "gone" }),
    ];
    const grammar = buildConstructionGrammar({ pieces, rootKey: "r" });
    expect(grammar.floatingKeys).toEqual(["lost"]);
    const laid = layoutConstruction(grammar);

    expect(laid.floatingKeys).toEqual(["lost"]);
    const floating = laid.byKey.get("lost");
    expect(floating).toBeDefined();
    expect(floating?.position.x).toBeGreaterThanOrEqual(17);
    expect(laid.bounds.width).toBeGreaterThan(0);
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);

    // The same defect one step further: a set in which EVERY piece floats is
    // not "a root with no children" at all, because there is no root. Both
    // rows are the same class, so a fix must cover the class rather than its
    // first row.
    const allFloating = buildConstructionGrammar({
      pieces: [
        piece({ pieceKey: "a", label: "A", ticketExternalId: "a", parentKey: "gone" }),
        piece({ pieceKey: "b", label: "B", ticketExternalId: "b", parentKey: "gone" }),
      ],
      rootKey: null,
    });
    expect(allFloating.floatingKeys).toEqual(["a", "b"]);
    const laidAll = layoutConstruction(allFloating);
    expect(laidAll.byKey.get("a")).toBeDefined();
    expect(laidAll.byKey.get("b")).toBeDefined();
    expect(laidAll.byKey.get("a")?.position).not.toEqual(laidAll.byKey.get("b")?.position);
    expect(laidAll.bounds.width).toBeGreaterThan(0);
    for (const value of numbersOf(laidAll)) expect(Number.isFinite(value)).toBe(true);
  });

  it("is total when the root could not be resolved", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: "no-such-root" });
    expect(grammar.unresolvedRootKey).toBe("no-such-root");
    const laid = layoutConstruction(grammar);
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
    expect(laid.pieces.length + laid.hiddenKeys.length).toBeGreaterThan(0);
  });
});

describe("depth has no constant (UX-6)", () => {
  function deepLayout(depth: number): {
    grammar: ConstructionGrammarResult;
    laid: ReturnType<typeof layoutConstruction>;
  } {
    const tree = buildDeepTree(depth);
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    return { grammar, laid: layoutConstruction(grammar) };
  }

  it("keeps every position and footprint inside rootBounds at depth 6", () => {
    const { grammar, laid } = deepLayout(6);
    // Non-vacuity: the tree really does reach depth 6 below the initiative.
    expect(Math.max(...grammar.pieces.map((p) => p.depth))).toBe(6);
    expect(grammar.floatingKeys).toEqual([]);
    expect(laid.pieces).toHaveLength(grammar.pieces.length);
    for (const placement of laid.pieces) {
      expect({
        key: placement.pieceKey,
        inside: contains(laid.rootBounds, placement.footprint),
      }).toEqual({ key: placement.pieceKey, inside: true });
      expect(placement.position.x).toBeGreaterThanOrEqual(laid.rootBounds.x - 1e-9);
      expect(placement.position.y).toBeGreaterThanOrEqual(laid.rootBounds.y - 1e-9);
      expect(placement.position.x).toBeLessThanOrEqual(
        laid.rootBounds.x + laid.rootBounds.width + 1e-9,
      );
      expect(placement.position.y).toBeLessThanOrEqual(
        laid.rootBounds.y + laid.rootBounds.height + 1e-9,
      );
    }
    for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
  });

  it("nests every footprint inside its parent's at depth 6", () => {
    const { grammar, laid } = deepLayout(6);
    let checked = 0;
    for (const p of grammar.pieces) {
      if (p.parentKey === null || !grammar.byKey.has(p.parentKey)) continue;
      const child = laid.byKey.get(p.pieceKey);
      const parent = laid.byKey.get(p.parentKey);
      if (child === undefined || parent === undefined) continue;
      expect({ key: p.pieceKey, nested: contains(parent.footprint, child.footprint) }).toEqual({
        key: p.pieceKey,
        nested: true,
      });
      checked += 1;
    }
    // Non-vacuity: 126 parent-child pairs in a binary tree of depth 6.
    expect(checked).toBe(grammar.pieces.length - 1);
    expect(checked).toBeGreaterThan(100);
  });

  // UX-6 — depth 3 and depth 6 are the same code path, so the rule must not
  // change character at the depth live data happens to stop at.
  it("degrades smoothly from depth 1 to depth 7 rather than throwing or escaping", () => {
    for (const depth of [1, 2, 3, 4, 5, 6, 7]) {
      const { grammar, laid } = deepLayout(depth);
      expect({ depth, emitted: laid.pieces.length }).toEqual({
        depth,
        emitted: grammar.pieces.length,
      });
      for (const placement of laid.pieces) {
        expect({
          depth,
          key: placement.pieceKey,
          inside: contains(laid.rootBounds, placement.footprint),
        }).toEqual({ depth, key: placement.pieceKey, inside: true });
      }
      for (const value of numbersOf(laid)) expect(Number.isFinite(value)).toBe(true);
    }
  });

  // BREAK: a rule with a hidden depth constant collapses every level past it to
  // one point. Deeper pieces must stay distinguishable from one another.
  it("gives the deepest siblings distinct positions at depth 6", () => {
    const { grammar, laid } = deepLayout(6);
    const deepest = grammar.pieces.filter((p) => p.depth === 6).map((p) => p.pieceKey);
    expect(deepest).toHaveLength(64);
    const positions = new Set(deepest.map((key) => JSON.stringify(laid.byKey.get(key)?.position)));
    expect(positions.size).toBe(deepest.length);
  });
});

describe("supporting edges default to none (UX-7)", () => {
  it("makes the no-options call byte-identical to the explicit empty one", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const implicit = JSON.stringify(layoutConstruction(grammar));
    expect(JSON.stringify(layoutConstruction(grammar, {}))).toBe(implicit);
    expect(JSON.stringify(layoutConstruction(grammar, { supporting: [] }))).toBe(implicit);
    expect(JSON.stringify(layoutConstruction(grammar, { collapsedKeys: [] }))).toBe(implicit);
    expect(JSON.stringify(layoutConstruction(grammar, { supporting: [], collapsedKeys: [] }))).toBe(
      implicit,
    );
  });

  it("emits supportLayer 0 for every piece when no supporting edge is given", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const laid = layoutConstruction(grammar);
    expect(laid.pieces.length).toBeGreaterThan(0);
    expect([...new Set(laid.pieces.map((p) => p.supportLayer))]).toEqual([0]);
  });
});
