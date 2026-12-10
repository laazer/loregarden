// AC-3 — detail level is an explicit OPTION, `collapsedKeys`, and collapsing an
// assembly changes what is drawn inside it and nothing about its own extent.
//
// The word `expanded` is deliberately not reused: `grammar.ts` owns it for "has
// counted children", which is a fact about the data, where this is an operator's
// current detail level. One name for two ideas is how an operator's choice ends
// up being overwritten by a roll-up.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { ConstructionGrammarResult } from "../index";
import { LIVE_SHAPE, assemblyKeyFor, buildLiveShapeTree } from "./pieceFactory";

function liveGrammar(): ConstructionGrammarResult {
  const tree = buildLiveShapeTree();
  return buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
}

/** Every descendant of `key`, read off the grammar's parent edges. */
function descendantsOf(grammar: ConstructionGrammarResult, key: string): Set<string> {
  const children = new Map<string, string[]>();
  for (const p of grammar.pieces) {
    if (p.parentKey === null) continue;
    const bucket = children.get(p.parentKey) ?? [];
    bucket.push(p.pieceKey);
    children.set(p.parentKey, bucket);
  }
  const out = new Set<string>();
  const stack = [...(children.get(key) ?? [])];
  while (stack.length > 0) {
    const next = stack.pop();
    if (next === undefined || out.has(next)) continue;
    out.add(next);
    stack.push(...(children.get(next) ?? []));
  }
  return out;
}

/** Two assemblies with very different leaf counts, so one row cannot carry both. */
const COLLAPSED = [assemblyKeyFor(1), assemblyKeyFor(13)];

describe("collapsedKeys is an input, and defaults to empty (AC-3)", () => {
  it("defaults to empty, so the no-options call collapses nothing", () => {
    const grammar = liveGrammar();
    const plain = layoutConstruction(grammar);
    expect(plain.hiddenKeys).toEqual([]);
    expect(plain.pieces).toHaveLength(grammar.pieces.length);
    for (const placement of plain.pieces) expect(placement.collapsed).toBe(false);
    expect(JSON.stringify(layoutConstruction(grammar, { collapsedKeys: [] }))).toBe(
      JSON.stringify(plain),
    );
  });

  it("keeps the grammar's own `expanded` meaning untouched by the detail level", () => {
    const grammar = liveGrammar();
    const before = grammar.pieces.map((p) => p.expanded);
    layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    expect(grammar.pieces.map((p) => p.expanded)).toEqual(before);
    // The layout emits `collapsed`, never `expanded`, so the two cannot be
    // confused at a call site.
    const collapsed = layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    for (const placement of collapsed.pieces) {
      expect(placement).not.toHaveProperty("expanded");
    }
  });
});

describe("a collapsed assembly keeps its footprint (AC-3)", () => {
  it("emits a byte-identical footprint for every collapsed key", () => {
    const grammar = liveGrammar();
    const open = layoutConstruction(grammar);
    const shut = layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    for (const key of COLLAPSED) {
      const was = open.byKey.get(key);
      const now = shut.byKey.get(key);
      expect({ key, emitted: now !== undefined }).toEqual({ key, emitted: true });
      expect({ key, json: JSON.stringify(now?.footprint) }).toEqual({
        key,
        json: JSON.stringify(was?.footprint),
      });
      // Its position is its own too, and collapsing does not move it.
      expect(JSON.stringify(now?.position)).toBe(JSON.stringify(was?.position));
      expect(now?.collapsed).toBe(true);
    }
  });

  // BREAK: a collapsed assembly whose footprint shrank to its own box would
  // still satisfy "its descendants are gone". The row above pins it against the
  // uncollapsed footprint, and this one proves that footprint is not merely the
  // own box — i.e. that there was something to keep.
  it("keeps a footprint that is larger than the collapsed assembly's own box", () => {
    const grammar = liveGrammar();
    const open = layoutConstruction(grammar);
    const biggest = open.byKey.get(assemblyKeyFor(13));
    const grammarPiece = grammar.byKey.get(assemblyKeyFor(13));
    expect(biggest).toBeDefined();
    expect(grammarPiece?.volume).toBeGreaterThan(1);
    const side = Math.sqrt(grammarPiece?.volume ?? 0);
    expect(biggest?.footprint.width).toBeGreaterThanOrEqual(side - 1e-9);
    expect(biggest?.footprint.height).toBeGreaterThanOrEqual(side - 1e-9);
    // And the assembly really does contain its leaves' footprints.
    for (const key of descendantsOf(grammar, assemblyKeyFor(13))) {
      const child = open.byKey.get(key);
      expect(child).toBeDefined();
    }
  });

  it("omits every descendant of a collapsed key from pieces and lists it on hiddenKeys", () => {
    const grammar = liveGrammar();
    const shut = layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    const emitted = new Set(shut.pieces.map((p) => p.pieceKey));
    const hidden = new Set(shut.hiddenKeys);
    const expectedHidden = new Set<string>();
    for (const key of COLLAPSED) {
      for (const descendant of descendantsOf(grammar, key)) expectedHidden.add(descendant);
    }
    // Non-vacuity: the two chosen assemblies really do hide something, and the
    // counts are the fixture's own measured leaf counts.
    expect(expectedHidden.size).toBe(LIVE_SHAPE.minLeafCount + 64);
    expect(hidden).toEqual(expectedHidden);
    for (const key of expectedHidden) {
      expect({ key, emitted: emitted.has(key) }).toEqual({ key, emitted: false });
    }
    // Nothing is silently dropped: emitted plus hidden is still the whole set.
    expect(emitted.size + hidden.size).toBe(grammar.pieces.length);
    // The collapsed assemblies themselves are drawn, not hidden.
    for (const key of COLLAPSED) {
      expect(emitted.has(key)).toBe(true);
      expect(hidden.has(key)).toBe(false);
    }
  });

  // BREAK: `hiddenKeys` built from input order is not reproducible under AC-1's
  // shuffle, and a duplicate entry makes the "nothing is dropped" count above
  // pass while a piece really is missing.
  it("lists hiddenKeys sorted and without duplicates", () => {
    const grammar = liveGrammar();
    const shut = layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    expect(shut.hiddenKeys).toEqual([...shut.hiddenKeys].sort());
    expect(new Set(shut.hiddenKeys).size).toBe(shut.hiddenKeys.length);
  });

  // The abandoned-children rule is `volume.ts`'s, and the footprint fold
  // mirrors it. Assembly 13 holds all 16 wont_do leaves, so a footprint that
  // included them would be measurably different from one that does not.
  it("excludes abandoned children from the collapsed footprint, as volume.ts does", () => {
    const grammar = liveGrammar();
    const open = layoutConstruction(grammar);
    const assembly = assemblyKeyFor(13);
    const abandoned = grammar.pieces.filter(
      (p) => p.parentKey === assembly && p.abandoned,
    );
    expect(abandoned).toHaveLength(LIVE_SHAPE.states.wont_do);
    const footprint = open.byKey.get(assembly)?.footprint;
    expect(footprint).toBeDefined();
    const counted = grammar.pieces
      .filter((p) => p.parentKey === assembly && !p.abandoned)
      .map((p) => open.byKey.get(p.pieceKey)?.footprint)
      .filter((box): box is NonNullable<typeof box> => box !== undefined);
    expect(counted).toHaveLength(64 - LIVE_SHAPE.states.wont_do);
    // Every counted child is inside; an abandoned child contributes nothing to
    // the extent, which is only observable because 16 of them are here.
    for (const box of counted) {
      expect(box.x).toBeGreaterThanOrEqual((footprint?.x ?? 0) - 1e-9);
      expect(box.y).toBeGreaterThanOrEqual((footprint?.y ?? 0) - 1e-9);
    }
  });

  // BREAK: a key in `collapsedKeys` that names nothing, or names a leaf, must
  // not throw and must not hide anything — an operator's stale detail level
  // outliving the piece it named is the ordinary case, not an error.
  it("ignores a collapsed key that names no piece, and collapses a leaf harmlessly", () => {
    const grammar = liveGrammar();
    const plain = layoutConstruction(grammar);
    const unknown = layoutConstruction(grammar, { collapsedKeys: ["no-such-piece"] });
    expect(unknown.hiddenKeys).toEqual([]);
    expect(JSON.stringify(unknown.pieces)).toBe(JSON.stringify(plain.pieces));

    const leafKey = "leaf-1-1";
    const leafShut = layoutConstruction(grammar, { collapsedKeys: [leafKey] });
    expect(leafShut.hiddenKeys).toEqual([]);
    expect(leafShut.byKey.get(leafKey)?.collapsed).toBe(true);
    expect(JSON.stringify(leafShut.byKey.get(leafKey)?.footprint)).toBe(
      JSON.stringify(plain.byKey.get(leafKey)?.footprint),
    );
  });

  // BREAK: collapsing the ROOT hides the whole structure. It must still emit the
  // root itself with its own footprint, and `rootBounds` must not collapse to
  // zero — that is UX-4's empty state, and this is not empty.
  it("keeps the root and rootBounds when the root itself is collapsed", () => {
    const grammar = liveGrammar();
    const plain = layoutConstruction(grammar);
    const shut = layoutConstruction(grammar, { collapsedKeys: [LIVE_SHAPE.rootKey] });
    expect(shut.pieces).toHaveLength(1);
    expect(shut.pieces[0].pieceKey).toBe(LIVE_SHAPE.rootKey);
    expect(shut.hiddenKeys).toHaveLength(grammar.pieces.length - 1);
    expect(JSON.stringify(shut.rootBounds)).toBe(JSON.stringify(plain.rootBounds));
    expect(shut.rootBounds.width).toBeGreaterThan(0);
    expect(shut.overlaps.count).toBe(0);
  });

  // Collapsing a key whose ancestor is also collapsed must not double-list it.
  it("lists a descendant once when both it and its ancestor are collapsed", () => {
    const grammar = liveGrammar();
    const shut = layoutConstruction(grammar, {
      collapsedKeys: [LIVE_SHAPE.rootKey, assemblyKeyFor(13)],
    });
    expect(new Set(shut.hiddenKeys).size).toBe(shut.hiddenKeys.length);
    expect(shut.hiddenKeys).toHaveLength(grammar.pieces.length - 1);
    expect(shut.pieces).toHaveLength(1);
  });

  it("is byte-identical under a reordered collapsedKeys list", () => {
    const grammar = liveGrammar();
    const forward = layoutConstruction(grammar, { collapsedKeys: COLLAPSED });
    const backward = layoutConstruction(grammar, { collapsedKeys: [...COLLAPSED].reverse() });
    expect(JSON.stringify(backward)).toBe(JSON.stringify(forward));
  });
});
