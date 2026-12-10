// UX-3 and UX-5 — the structure at the largest realistic volume, and the
// overlaps it reports rather than hides.
//
// The fixture is the corrected measured shape of init-tinkercg-build-1 (live
// database, read-only 2026-12-09): 14 assemblies holding 6, 6, 6, 7, 7, 9, 10,
// 12, 17, 19, 23, 27, 64, 65 leaves.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { Box, ConstructionGrammarResult, ConstructionLayoutResult } from "../index";
import { LIVE_SHAPE, assemblyKeyFor, buildLiveShapeTree } from "./pieceFactory";
import { contains, numbersOf, overlapsStrictly } from "./layoutHelpers";

/**
 * The measured overlap pair count over the UX-3 shape.
 *
 * UX-5 asks for this as a LITERAL, so a regression shows up as a changed number
 * rather than as a quietly different drawing. It is left at a value no correct
 * implementation can produce, because test-design cannot measure it before the
 * placement rule exists: the implement stage replaces it with the figure it
 * measures, and records that figure for the verify stage's evidence. A guess
 * here would be worse than a hole, because a guess can coincidentally pass.
 */
const MEASURED_OVERLAP_PAIRS = -1;

const ZERO_BOX: Box = { x: 0, y: 0, width: 0, height: 0 };

function liveGrammar(): ConstructionGrammarResult {
  const tree = buildLiveShapeTree();
  return buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
}

/** Ancestor-or-self pairs: they always overlap by containment, so they are not findings. */
function ancestorPairs(grammar: ConstructionGrammarResult): Set<string> {
  const pairs = new Set<string>();
  for (const p of grammar.pieces) {
    let current = p.parentKey;
    while (current !== null && grammar.byKey.has(current)) {
      pairs.add([p.pieceKey, current].sort().join(" "));
      current = grammar.byKey.get(current)?.parentKey ?? null;
    }
  }
  return pairs;
}

function areaOf(box: Box): number {
  return box.width * box.height;
}

describe("the structure at the largest realistic volume (UX-3)", () => {
  let grammar: ConstructionGrammarResult;
  let laid: ConstructionLayoutResult;

  // Built in beforeAll, not in the describe body: a layout that throws at build
  // time would otherwise fail the whole file at collection.
  beforeAll(() => {
    grammar = liveGrammar();
    laid = layoutConstruction(grammar);
  });

  it("lays out all 293 pieces with no NaN and no non-finite number", () => {
    expect(laid.pieces).toHaveLength(LIVE_SHAPE.pieceCount);
    const numbers = numbersOf(laid);
    expect(numbers.length).toBeGreaterThan(LIVE_SHAPE.pieceCount);
    for (const value of numbers) {
      expect(Number.isNaN(value)).toBe(false);
      expect(Number.isFinite(value)).toBe(true);
    }
  });

  // The 1:3 cap is DERIVED, not rendered: -2893's visual_qa captured 1440x900
  // and the Construction tab gets roughly a 1000x600 panel, so anything wider
  // than 3:1 scales under a third of that panel's height to fit, at which point
  // the six-leaf assemblies are a few pixels and the structure stops being
  // readable. A square root frame makes it 1:1, so this assertion is the guard
  // against the regression where the frame becomes volume-proportional in one
  // axis, not a discovery.
  it("keeps the overall bounds aspect ratio within 1:3", () => {
    expect(laid.bounds.width).toBeGreaterThan(0);
    expect(laid.bounds.height).toBeGreaterThan(0);
    const ratio = Math.max(
      laid.bounds.width / laid.bounds.height,
      laid.bounds.height / laid.bounds.width,
    );
    expect(ratio).toBeLessThanOrEqual(3);
  });

  it("keeps every footprint inside rootBounds, with no floating piece today", () => {
    expect(grammar.floatingKeys).toEqual([]);
    expect(laid.floatingKeys).toEqual([]);
    expect(JSON.stringify(laid.bounds)).toBe(JSON.stringify(laid.rootBounds));
    for (const placement of laid.pieces) {
      expect({
        key: placement.pieceKey,
        inside: contains(laid.rootBounds, placement.footprint),
      }).toEqual({ key: placement.pieceKey, inside: true });
    }
  });

  // BREAK: the aspect and containment rows above all pass for a layout that
  // ignores `volume` and draws every piece the same size, which would lose the
  // 10.8x weight trap the grammar exists to disclose, and is why the `kept-for:`
  // marker on index.ts names geometry as volume's consumer.
  it("draws the 65-leaf assembly larger than the 6-leaf one", () => {
    expect(grammar.byKey.get(assemblyKeyFor(1))?.volume).toBe(LIVE_SHAPE.minLeafCount);
    expect(grammar.byKey.get(assemblyKeyFor(14))?.volume).toBe(LIVE_SHAPE.maxLeafCount);
    const smallest = laid.byKey.get(assemblyKeyFor(1))?.footprint ?? ZERO_BOX;
    const largest = laid.byKey.get(assemblyKeyFor(14))?.footprint ?? ZERO_BOX;
    expect(areaOf(largest)).toBeGreaterThan(areaOf(smallest));
    // And distinct volumes give distinct extents: 11 distinct leaf counts, so
    // 11 distinct assembly footprint areas and not 14 or 1.
    const assemblyAreas = new Set(
      Array.from({ length: LIVE_SHAPE.assemblyCount }, (_unused, i) =>
        areaOf(laid.byKey.get(assemblyKeyFor(i + 1))?.footprint ?? ZERO_BOX).toFixed(9),
      ),
    );
    expect(assemblyAreas.size).toBe(LIVE_SHAPE.distinctLeafCounts);
  });
});

describe("overlap is reported, never hidden (UX-5)", () => {
  it("reports the measured overlap pair count as a literal", () => {
    const laid = layoutConstruction(liveGrammar());
    expect(laid.overlaps.count).toBe(MEASURED_OVERLAP_PAIRS);
    expect(laid.overlaps.pairs).toHaveLength(MEASURED_OVERLAP_PAIRS);
  });

  // BREAK: `count` and `pairs` can disagree, and the cheapest wrong
  // implementation reports a count with an empty pair list, which reads as
  // "there are overlaps and we will not say where".
  it("keeps count and pairs in agreement, deduplicated and sorted", () => {
    const laid = layoutConstruction(liveGrammar());
    expect(laid.overlaps.count).toBe(laid.overlaps.pairs.length);
    const serialized = laid.overlaps.pairs.map((pair) => pair.join(" "));
    expect(new Set(serialized).size).toBe(serialized.length);
    expect(serialized).toEqual([...serialized].sort());
    for (const [a, b] of laid.overlaps.pairs) {
      // Lexicographic within the pair, so one unordered pair has one spelling.
      expect(a < b).toBe(true);
    }
  });

  // The row that makes the literal above a measurement rather than a magic
  // number: every reported pair is real, and every real pair is reported,
  // recomputed from the emitted footprints.
  it("reports exactly the pairs whose emitted footprints really overlap", () => {
    const grammar = liveGrammar();
    const laid = layoutConstruction(grammar);
    const relatives = ancestorPairs(grammar);
    const expected: string[] = [];
    for (let i = 0; i < laid.pieces.length; i += 1) {
      for (let j = i + 1; j < laid.pieces.length; j += 1) {
        const a = laid.pieces[i];
        const b = laid.pieces[j];
        // An ancestor and its descendant overlap BY CONSTRUCTION, because the
        // footprint fold nests one inside the other. Reporting those would bury
        // the pairs an operator can act on under hundreds that mean nothing.
        if (relatives.has([a.pieceKey, b.pieceKey].sort().join(" "))) continue;
        if (!overlapsStrictly(a.footprint, b.footprint)) continue;
        expected.push([a.pieceKey, b.pieceKey].sort().join(" "));
      }
    }
    const reported = laid.overlaps.pairs.map((pair) => [...pair].sort().join(" "));
    expect([...reported].sort()).toEqual([...expected].sort());
  });

  it("does not report an ancestor and its descendant, which always overlap", () => {
    const grammar = liveGrammar();
    const laid = layoutConstruction(grammar);
    const relatives = ancestorPairs(grammar);
    expect(relatives.size).toBeGreaterThan(LIVE_SHAPE.leafCount);
    for (const [a, b] of laid.overlaps.pairs) {
      expect(relatives.has([a, b].sort().join(" "))).toBe(false);
    }
    // Non-vacuity: the containment the exclusion is about really is present.
    const root = laid.byKey.get(LIVE_SHAPE.rootKey)?.footprint ?? ZERO_BOX;
    const assembly = laid.byKey.get(assemblyKeyFor(14))?.footprint ?? ZERO_BOX;
    expect(overlapsStrictly(root, assembly)).toBe(true);
  });

  it("names only emitted pieces in its pairs, never a hidden one", () => {
    const grammar = liveGrammar();
    const laid = layoutConstruction(grammar, { collapsedKeys: [assemblyKeyFor(14)] });
    const emitted = new Set(laid.pieces.map((p) => p.pieceKey));
    const hidden = new Set(laid.hiddenKeys);
    expect(hidden.size).toBe(LIVE_SHAPE.maxLeafCount);
    for (const [a, b] of laid.overlaps.pairs) {
      expect(emitted.has(a)).toBe(true);
      expect(emitted.has(b)).toBe(true);
      expect(hidden.has(a)).toBe(false);
      expect(hidden.has(b)).toBe(false);
    }
  });
});
