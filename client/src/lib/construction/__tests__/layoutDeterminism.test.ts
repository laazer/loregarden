// AC-1 — `layoutConstruction` is a pure function of the grammar result and its
// options, byte-identical across input ORDER.
//
// The shuffle is the whole point. `grammar.ts` builds `byKey` and every child
// list in INPUT order, so an implementation that accumulates a running offset or
// a cursor over either passes two calls on one array, type-checks, reads as
// pure, and is wrong on live data — where the API's ordering is not the one the
// fixture happens to have.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { ConstructionPiece } from "../index";
import { buildLiveShapeTree } from "./pieceFactory";
import { shuffled } from "./layoutHelpers";

/** The seed AC-1 names. One fixed value, so a failure is reproducible. */
const SHUFFLE_SEED = 20261209;

function layoutOf(pieces: readonly ConstructionPiece[], rootKey: string): string {
  const grammar = buildConstructionGrammar({ pieces: [...pieces], rootKey });
  return JSON.stringify(layoutConstruction(grammar));
}

describe("determinism across input order (AC-1)", () => {
  it("lays out a shuffled piece array byte-identically", () => {
    const tree = buildLiveShapeTree();
    const reordered = shuffled(tree.pieces, SHUFFLE_SEED);
    expect(layoutOf(reordered, tree.rootKey)).toBe(layoutOf(tree.pieces, tree.rootKey));
  });

  // Non-vacuity: a shuffle that returned its input would make the row above a
  // second same-array test, which is the test AC-1 says is not enough.
  it("actually reordered the piece array it shuffled", () => {
    const tree = buildLiveShapeTree();
    const reordered = shuffled(tree.pieces, SHUFFLE_SEED);
    expect(reordered).toHaveLength(tree.pieces.length);
    expect(new Set(reordered.map((p) => p.pieceKey))).toEqual(
      new Set(tree.pieces.map((p) => p.pieceKey)),
    );
    const order = reordered.map((p) => p.pieceKey);
    const original = tree.pieces.map((p) => p.pieceKey);
    expect(order).not.toEqual(original);
    const moved = order.filter((key, index) => key !== original[index]).length;
    expect(moved).toBeGreaterThan(original.length / 2);
  });

  it("is byte-identical on two calls over one unshuffled input", () => {
    const tree = buildLiveShapeTree();
    expect(layoutOf(tree.pieces, tree.rootKey)).toBe(layoutOf(tree.pieces, tree.rootKey));
  });

  // BREAK: one shuffle can get lucky — an input-order fold whose accumulated
  // value happens to land the same way. Ten seeds do not.
  it("is byte-identical under ten different shuffles", () => {
    const tree = buildLiveShapeTree();
    const expected = layoutOf(tree.pieces, tree.rootKey);
    const seeds = [1, 2, 3, 5, 8, 13, 21, 34, 55, 89];
    const orders = new Set<string>();
    for (const seed of seeds) {
      const reordered = shuffled(tree.pieces, seed);
      orders.add(reordered.map((p) => p.pieceKey).join("|"));
      expect(layoutOf(reordered, tree.rootKey)).toBe(expected);
    }
    // Non-vacuity: the ten seeds produced ten different orders.
    expect(orders.size).toBe(seeds.length);
  });

  // BREAK: a module-level cache keyed on something coarser than the whole input
  // (a piece count, a root key) returns the FIRST tree's answer for the second.
  // Interleaving two different trees is the only way that shows up.
  it("does not carry state between calls on different trees", () => {
    const tree = buildLiveShapeTree();
    const trimmed = tree.pieces.filter((p) => p.pieceKey !== "leaf-14-65");
    const fullFirst = layoutOf(tree.pieces, tree.rootKey);
    const trimmedAfter = layoutOf(trimmed, tree.rootKey);
    const trimmedFirst = layoutOf(trimmed, tree.rootKey);
    const fullAfter = layoutOf(tree.pieces, tree.rootKey);
    expect(trimmedAfter).toBe(trimmedFirst);
    expect(fullAfter).toBe(fullFirst);
    // Non-vacuity: removing a piece really does change the answer.
    expect(trimmedFirst).not.toBe(fullFirst);
  });

  // BREAK: `JSON.stringify` pins KEY ORDER too, which is what makes it the
  // comparison AC-1 names. A result assembled in a different field order on the
  // second call would pass a deep-equality check and fail this one.
  it("pins key order, not only values", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const a = layoutConstruction(grammar);
    const b = layoutConstruction(grammar);
    expect(JSON.stringify(a)).toBe(JSON.stringify(b));
    expect(JSON.stringify(Object.keys(a))).toBe(JSON.stringify(Object.keys(b)));
  });

  // BREAK: `JSON.stringify` CANNOT SEE A MAP. `JSON.stringify({ byKey: new Map(
  // [["a", 1]]) })` is `{"byKey":{}}`, so every byte-identity row in this file —
  // the shuffle, the ten shuffles, the two calls on one array — is blind to
  // `byKey`'s contents AND to its iteration order. A layout that built `byKey`
  // by walking `grammar.byKey`, which `grammar.ts` fills in INPUT order, would
  // hand -2896 and the blueprint diff a map whose order changes with the API's
  // response order while passing AC-1's stated comparison. That is the exact
  // defect AC-1 exists to forbid, in the one field the comparison cannot reach,
  // so `byKey` is serialized by hand here and compared across the shuffle.
  it("keeps byKey byte-identical across the shuffle, which stringify cannot see", () => {
    const tree = buildLiveShapeTree();
    const reordered = shuffled(tree.pieces, SHUFFLE_SEED);
    expect(reordered.map((p) => p.pieceKey)).not.toEqual(tree.pieces.map((p) => p.pieceKey));

    const serializeByKey = (pieces: readonly ConstructionPiece[]): string => {
      const grammar = buildConstructionGrammar({ pieces: [...pieces], rootKey: tree.rootKey });
      const laid = layoutConstruction(grammar);
      // Entries in ITERATION order, so the order is part of the comparison and
      // not normalised away by sorting it first.
      return JSON.stringify([...laid.byKey.entries()]);
    };

    const fromOriginal = serializeByKey(tree.pieces);
    expect(serializeByKey(reordered)).toBe(fromOriginal);
    // Non-vacuity: the hand-rolled serialization really does carry the entries,
    // where the stringify every other row uses collapses them to `{}`.
    expect(fromOriginal).toContain("footprint");
    expect(fromOriginal.length).toBeGreaterThan(1000);
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    expect(JSON.stringify(layoutConstruction(grammar))).toContain('"byKey":{}');
  });

  // BREAK: and `byKey` must agree with `pieces`, in both membership and order.
  // UX-2 gives `pieces` the back-to-front order -2896 paints in; a `byKey` built
  // from a different traversal would disagree with it invisibly, because the row
  // above only proves it is STABLE, not that it is the same map.
  it("builds byKey from pieces, in the same order", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const laid = layoutConstruction(grammar);
    expect([...laid.byKey.keys()]).toEqual(laid.pieces.map((p) => p.pieceKey));
    for (const placement of laid.pieces) {
      expect(laid.byKey.get(placement.pieceKey)).toBe(placement);
    }
  });

  it("does not mutate the grammar result it was handed", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const before = JSON.stringify({
      pieces: grammar.pieces,
      floatingKeys: grammar.floatingKeys,
      rootKey: grammar.rootKey,
      unresolvedRootKey: grammar.unresolvedRootKey,
    });
    layoutConstruction(grammar, { collapsedKeys: ["asm-01"] });
    layoutConstruction(grammar);
    const after = JSON.stringify({
      pieces: grammar.pieces,
      floatingKeys: grammar.floatingKeys,
      rootKey: grammar.rootKey,
      unresolvedRootKey: grammar.unresolvedRootKey,
    });
    expect(after).toBe(before);
  });

  // BREAK: the options are part of the pure function's input. A layout that
  // retained the previous call's `collapsedKeys` would pass every row above.
  it("does not let one call's options leak into the next", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const plain = JSON.stringify(layoutConstruction(grammar));
    layoutConstruction(grammar, { collapsedKeys: ["asm-13", "asm-14"] });
    expect(JSON.stringify(layoutConstruction(grammar))).toBe(plain);
  });

  // BREAK: a frozen options object proves the module reads rather than sorts
  // its input arrays in place. An in-place `.sort()` on `collapsedKeys` throws
  // on a frozen array and silently reorders the caller's array otherwise.
  it("treats the options arrays as read-only", () => {
    const tree = buildLiveShapeTree();
    const grammar = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const collapsedKeys = Object.freeze(["asm-14", "asm-01"]);
    const supporting = Object.freeze([]);
    expect(() => layoutConstruction(grammar, { collapsedKeys, supporting })).not.toThrow();
    expect(collapsedKeys).toEqual(["asm-14", "asm-01"]);
  });
});
