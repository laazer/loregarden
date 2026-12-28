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
 * AC-1c (lg-construction-view-2895) — the three archetypes, and the split this
 * file is organised around.
 *
 * The ARCHETYPE-INDEPENDENT rows (no NaN or non-finite number, every footprint
 * inside `rootBounds`, bounds aspect within 1:3, count and pairs in agreement,
 * no ancestor-descendant pair, only emitted pieces named) run under all three
 * with NO NEW LITERAL, because each is true by construction rather than by
 * measurement — containment makes every own-box origin lie in the root frame
 * `[0, 16]^2` and every side is at most `sqrt(262) = 16.19`, so `bounds` is
 * inside `[0, 32.19]^2` while the root's own box alone is `16.19 x 16.19`,
 * giving a ratio of at most 1.99 under every archetype.
 *
 * The two MEASURED rows read emitted POSITIONS and so are not
 * archetype-independent: the overlap pair count and the distinct-assembly-area
 * floor. Each carries its own literal per archetype, recomputed in the row that
 * asserts it. Tower and Bridge will report MORE overlaps than Village — 14
 * assemblies on one bottom edge inside a span of 8 collide — and overlaps are
 * reported, never forbidden, so the answer is a measured number per archetype
 * and never a loosened assertion.
 */
const ARCHETYPES = ["village", "tower", "bridge"] as const;

type Archetype = (typeof ARCHETYPES)[number];

/**
 * The measured overlap pair count over the UX-3 shape: SHARED-PARENT pairs.
 *
 * UX-5 asks for this as a LITERAL, so a regression shows up as a changed number
 * rather than as a quietly different drawing. It carried -1 — a value no correct
 * implementation can produce — while the placement rule did not exist yet, and
 * it is now MEASURED at the rule the criteria settled on.
 *
 * The number is a measurement and not a magic constant because the row below
 * recomputes every shared-parent pair from the EMITTED footprints and compares
 * the two sets; the literal is what makes a changed drawing visible, and the
 * recomputation is what makes the literal true rather than merely stable.
 *
 * The scope is what moved: an exhaustive non-ancestor scan reports 3,725 pairs
 * on this shape and is quadratic in its own OUTPUT (every assembly frame sits
 * inside one root frame), measuring 15.53x at 4x the pieces against AC-5's 8x
 * linearity oracle. No implementation can satisfy both, so UX-5 reports the
 * pairs an operator can act on — one assembly's own leaves colliding, which is
 * what -2897's exploded view opens — and the cross-assembly saturation is
 * disclosed once by `layout.ts`'s `// ceiling:` marker.
 */
/**
 * PER ARCHETYPE, as AC-1c requires. `village` is MEASURED at HEAD `2b7c0ab2b`,
 * where it is the only rule that exists.
 *
 * `tower` and `bridge` carried `UNMEASURED` while the placement rule did not
 * exist, which is this file's existing precedent for a literal whose rule is not
 * written yet (the note above records `MEASURED_OVERLAP_PAIRS` carrying -1 for
 * exactly this reason). All three are now MEASURED, by running these rows at
 * `childFrame`'s three branches and reading the reported counts back:
 *
 *   village  1,081 shared-parent pairs,  3,725 exhaustive non-ancestor
 *   tower    2,584 shared-parent pairs, 12,801 exhaustive non-ancestor
 *   bridge   1,255 shared-parent pairs,  3,635 exhaustive non-ancestor
 *
 * Tower and Bridge report MORE shared-parent overlaps than Village, which the
 * criteria predicted and which is the reason each archetype takes its own
 * measured literal rather than a loosened assertion: Tower puts all 14
 * assemblies on one bottom edge inside a span of 8, so 2.39x Village; Bridge
 * pools them onto two banks, so 1.16x. Overlaps are REPORTED, never forbidden.
 *
 * The one figure that moves the other way is Bridge's EXHAUSTIVE count, 3,635
 * against Village's 3,725. That is not a contradiction: Bridge collides harder
 * WITHIN a bank (its shared-parent count is up) while two pieces on opposite
 * banks are span-separated in x and so cross-assembly pairs are lost faster than
 * sibling pairs are gained. Tower has no such separation and saturates: 12,801 is
 * 3.44x Village, which is the quantity `layout.ts`'s `// ceiling:` marker is
 * answerable for under this archetype.
 *
 * `refuses an unmeasured archetype literal` below fails loudly while a sentinel
 * is still in place, so "implement forgot to measure" is a red row rather than a
 * number nobody checked.
 */
const MEASURED_OVERLAP_PAIRS: Record<Archetype, number> = {
  village: 1081,
  tower: 2584,
  bridge: 1255,
};

/** The exhaustive non-ancestor count, carried so the scope is a number, not a claim. */
const EXHAUSTIVE_OVERLAP_PAIRS: Record<Archetype, number> = {
  village: 3725,
  tower: 12801,
  bridge: 3635,
};

/**
 * The distinct-assembly-area FLOOR, per archetype.
 *
 * Village's floor is `LIVE_SHAPE.distinctLeafCounts` (11 distinct leaf counts
 * across 14 assemblies) and its measured value is 14. The floor is a per
 * archetype literal rather than one shared number because the areas come from
 * emitted POSITIONS: Tower puts every assembly on one bottom edge, so two
 * assemblies holding the same leaf count can land on more nearly equal extents
 * than they do under Village, and a shared floor would either be unreachable
 * for one archetype or vacuous for another.
 *
 * MEASURED: all three answer 14, one distinct area per assembly, which is the
 * structural ceiling. The three literals are kept separate anyway, because they
 * are three measurements that happen to agree and not one shared fact: each
 * archetype's assemblies are spread by their OWN anchors (Tower's horizontal
 * offset and Bridge's vertical one are still the child's `u` and `v`), so the
 * collapse this floor exists to catch would show up in one column alone.
 */
const MEASURED_DISTINCT_ASSEMBLY_AREAS: Record<Archetype, number> = {
  village: 14,
  tower: 14,
  bridge: 14,
};

const ZERO_BOX: Box = { x: 0, y: 0, width: 0, height: 0 };

/**
 * Every measured literal, read back so a left-behind sentinel is a red row.
 *
 * BREAK: without this, `tower: -1` would sit in the table and only the two rows
 * that read it would fail — and a later edit that loosened those rows to an
 * inequality would make the whole archetype silently unmeasured again. This row
 * fails on the TABLE, not on the drawing.
 */
describe("the per-archetype literals are measured (AC-1c)", () => {
  it("refuses an unmeasured archetype literal", () => {
    for (const archetype of ARCHETYPES) {
      expect({
        archetype,
        overlaps: MEASURED_OVERLAP_PAIRS[archetype] >= 0,
        exhaustive: EXHAUSTIVE_OVERLAP_PAIRS[archetype] >= 0,
        areas: MEASURED_DISTINCT_ASSEMBLY_AREAS[archetype] >= 0,
      }).toEqual({ archetype, overlaps: true, exhaustive: true, areas: true });
    }
  });
});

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

/**
 * The group UX-5 calls "sharing a parent", read off the grammar's parent edges.
 *
 * A floating piece shares one group with every other floating piece, which is
 * UX-5's own wording: two floating keys whose anchors collide are reported as a
 * pair rather than silently stacked. A FRAME ROOT is its own group and is never
 * pooled with the floating strip — those are two different facts about a piece
 * (it is the top of the structure, against it could not be placed in the
 * structure at all), and pooling them would report the root as a floating
 * piece's sibling.
 */
function siblingKeyOf(grammar: ConstructionGrammarResult, pieceKey: string): string {
  const piece = grammar.byKey.get(pieceKey);
  if (piece === undefined) return `absent:${pieceKey}`;
  if (piece.floating) return "floating";
  const parentKey = piece.parentKey;
  if (parentKey === null || !grammar.byKey.has(parentKey)) return `frame-root:${pieceKey}`;
  if (grammar.byKey.get(parentKey)?.floating === true) return `frame-root:${pieceKey}`;
  return `parent:${parentKey}`;
}

function areaOf(box: Box): number {
  return box.width * box.height;
}

describe("the structure at the largest realistic volume (UX-3)", () => {
  let grammar: ConstructionGrammarResult;
  let laidBy: Map<Archetype, ConstructionLayoutResult>;

  // Built in beforeAll, not in the describe body: a layout that throws at build
  // time would otherwise fail the whole file at collection. One entry per
  // archetype (AC-1c), so each row below loops over the three.
  beforeAll(() => {
    grammar = liveGrammar();
    laidBy = new Map(ARCHETYPES.map((archetype) => [archetype, layoutConstruction(grammar, { archetype })]));
  });

  function laidFor(archetype: Archetype): ConstructionLayoutResult {
    const laid = laidBy.get(archetype);
    if (laid === undefined) throw new Error(`no layout built for ${archetype}`);
    return laid;
  }

  it("lays out all 293 pieces with no NaN and no non-finite number", () => {
    for (const archetype of ARCHETYPES) {
      const laid = laidFor(archetype);
      expect({ archetype, placed: laid.pieces.length }).toEqual({
        archetype,
        placed: LIVE_SHAPE.pieceCount,
      });
      const numbers = numbersOf(laid);
      expect(numbers.length).toBeGreaterThan(LIVE_SHAPE.pieceCount);
      for (const value of numbers) {
        expect({ archetype, nan: Number.isNaN(value) }).toEqual({ archetype, nan: false });
        expect({ archetype, finite: Number.isFinite(value) }).toEqual({
          archetype,
          finite: true,
        });
      }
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
    // AC-1c — archetype-independent, and NO NEW LITERAL: containment puts every
    // own-box origin in the root frame [0, 16]^2 and every side is at most
    // sqrt(262) = 16.19, so `bounds` is inside [0, 32.19]^2 while the root's own
    // box alone is 16.19 x 16.19 — a ratio of at most 1.99 under every rule.
    for (const archetype of ARCHETYPES) {
      const laid = laidFor(archetype);
      expect(laid.bounds.width).toBeGreaterThan(0);
      expect(laid.bounds.height).toBeGreaterThan(0);
      const ratio = Math.max(
        laid.bounds.width / laid.bounds.height,
        laid.bounds.height / laid.bounds.width,
      );
      expect({ archetype, within: ratio <= 3 }).toEqual({ archetype, within: true });
      // And the argued bound itself, so a drawing that crept from 1.99 to 2.9
      // is a changed number rather than a row that still passes.
      expect({ archetype, within: ratio <= 2 }).toEqual({ archetype, within: true });
    }
  });

  it("keeps every footprint inside rootBounds, with no floating piece today", () => {
    expect(grammar.floatingKeys).toEqual([]);
    for (const archetype of ARCHETYPES) {
      const laid = laidFor(archetype);
      expect({ archetype, floating: laid.floatingKeys }).toEqual({ archetype, floating: [] });
      expect({ archetype, bounds: JSON.stringify(laid.bounds) }).toEqual({
        archetype,
        bounds: JSON.stringify(laid.rootBounds),
      });
      for (const placement of laid.pieces) {
        expect({
          archetype,
          key: placement.pieceKey,
          inside: contains(laid.rootBounds, placement.footprint),
        }).toEqual({ archetype, key: placement.pieceKey, inside: true });
      }
    }
  });

  // BREAK: the aspect and containment rows above all pass for a layout that
  // ignores `volume` and draws every piece the same size, which would lose the
  // 10.8x weight trap the grammar exists to disclose, and is why the `kept-for:`
  // marker on index.ts names geometry as volume's consumer.
  it("draws the 65-leaf assembly larger than the 6-leaf one", () => {
    expect(grammar.byKey.get(assemblyKeyFor(1))?.volume).toBe(LIVE_SHAPE.minLeafCount);
    expect(grammar.byKey.get(assemblyKeyFor(14))?.volume).toBe(LIVE_SHAPE.maxLeafCount);
    for (const archetype of ARCHETYPES) {
      const laid = laidFor(archetype);
      const smallest = laid.byKey.get(assemblyKeyFor(1))?.footprint ?? ZERO_BOX;
      const largest = laid.byKey.get(assemblyKeyFor(14))?.footprint ?? ZERO_BOX;
      expect(areaOf(largest)).toBeGreaterThan(areaOf(smallest));
      // AT LEAST the 11 distinct leaf counts, which is this change's correction to
      // a row that asked for EXACTLY 11 and so demanded what AC-2 forbids. Exactly
      // 11 requires a footprint's extent to be a function of volume ALONE, so that
      // the three 6-leaf assemblies share one area. Positions come from anchors,
      // so two assemblies holding the same leaf count place their leaves
      // differently and have different extents; making extent volume-derived is
      // precisely the defect that sent this spec back, because the frame span
      // would then depend on volumes and every append would move every piece.
      //
      // MEASURED on this shape: 14 distinct areas across 14 assemblies, for 11
      // distinct leaf counts. The floor is the criterion; the ceiling is the
      // assembly count, and a layout collapsing to one area fails the floor.
      //
      // AC-1c — this is one of the two MEASURED rows, so the figure is a literal
      // PER ARCHETYPE, recomputed here from the emitted footprints. Not a
      // loosened `>= distinctLeafCounts` for all three: that inequality is
      // satisfied by any archetype at all and would hide a rule that collapsed
      // Tower's 14 assemblies onto three areas.
      const assemblyAreas = new Set(
        Array.from({ length: LIVE_SHAPE.assemblyCount }, (_unused, i) =>
          areaOf(laid.byKey.get(assemblyKeyFor(i + 1))?.footprint ?? ZERO_BOX).toFixed(9),
        ),
      );
      expect({ archetype, areas: assemblyAreas.size }).toEqual({
        archetype,
        areas: MEASURED_DISTINCT_ASSEMBLY_AREAS[archetype],
      });
      // The criterion's floor and the structural ceiling still hold around the
      // measured figure, so a literal edited to match a broken drawing is caught
      // by the criterion rather than only by the diff.
      expect(assemblyAreas.size).toBeGreaterThanOrEqual(LIVE_SHAPE.distinctLeafCounts);
      expect(assemblyAreas.size).toBeLessThanOrEqual(LIVE_SHAPE.assemblyCount);
    }
  });
});

describe("overlap is reported, never hidden (UX-5)", () => {
  it("reports the measured overlap pair count as a literal", () => {
    // AC-1c — the second MEASURED row: a literal PER archetype, never a
    // loosened assertion. Tower and Bridge are EXPECTED to report more pairs
    // than Village (14 assemblies on one bottom edge inside a span of 8
    // collide); overlap is reported, not forbidden, so the answer is a number.
    const grammar = liveGrammar();
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, { archetype });
      expect({ archetype, count: laid.overlaps.count }).toEqual({
        archetype,
        count: MEASURED_OVERLAP_PAIRS[archetype],
      });
      expect({ archetype, pairs: laid.overlaps.pairs.length }).toEqual({
        archetype,
        pairs: MEASURED_OVERLAP_PAIRS[archetype],
      });
    }
  });

  // BREAK: three literals in a table are satisfied by three equal numbers, and
  // an implementation that accepted `archetype` and ignored it would produce
  // exactly that — with whoever measured the table dutifully writing 1081
  // three times. The geometry says otherwise, so the row says it: the three
  // archetypes do not all report the same count on this shape.
  it("does not report one overlap count for all three archetypes", () => {
    const grammar = liveGrammar();
    const counts = ARCHETYPES.map(
      (archetype) => layoutConstruction(grammar, { archetype }).overlaps.count,
    );
    expect(new Set(counts).size).toBeGreaterThan(1);
  });

  // BREAK: `count` and `pairs` can disagree, and the cheapest wrong
  // implementation reports a count with an empty pair list, which reads as
  // "there are overlaps and we will not say where".
  it("keeps count and pairs in agreement, deduplicated and sorted", () => {
    // AC-1c — archetype-independent, and NO NEW LITERAL: it is an internal
    // agreement between two emitted fields, true whatever the placement rule.
    const grammar = liveGrammar();
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, { archetype });
      expect({ archetype, count: laid.overlaps.count }).toEqual({
        archetype,
        count: laid.overlaps.pairs.length,
      });
      const serialized = laid.overlaps.pairs.map((pair) => pair.join(" "));
      expect({ archetype, unique: new Set(serialized).size }).toEqual({
        archetype,
        unique: serialized.length,
      });
      expect({ archetype, sorted: JSON.stringify(serialized) }).toEqual({
        archetype,
        sorted: JSON.stringify([...serialized].sort()),
      });
      for (const [a, b] of laid.overlaps.pairs) {
        // Lexicographic within the pair, so one unordered pair has one spelling.
        expect({ archetype, ordered: a < b }).toEqual({ archetype, ordered: true });
      }
    }
  });

  // The row that makes the literal above a measurement rather than a magic
  // number: every reported pair is real, and every real pair is reported,
  // recomputed from the emitted footprints.
  //
  // Scoped to pieces that SHARE A PARENT, which is this change's correction to a
  // row that recomputed every non-ancestor pair and so could not agree with any
  // satisfiable implementation of AC-5. The scope lives in `siblingKeyOf`, read
  // off the GRAMMAR's own parent edges rather than off anything the layout
  // reports about itself, so this row is an independent recomputation and not a
  // restatement of the module's grouping.
  it("reports exactly the pairs whose emitted footprints really overlap", () => {
    // The row that makes each per-archetype literal a MEASUREMENT: it is
    // recomputed from the emitted footprints for every archetype, so a literal
    // edited to match a broken drawing still fails here.
    const grammar = liveGrammar();
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, { archetype });
      const relatives = ancestorPairs(grammar);
      const expected: string[] = [];
      for (let i = 0; i < laid.pieces.length; i += 1) {
        for (let j = i + 1; j < laid.pieces.length; j += 1) {
          const a = laid.pieces[i];
          const b = laid.pieces[j];
          if (siblingKeyOf(grammar, a.pieceKey) !== siblingKeyOf(grammar, b.pieceKey)) continue;
          // An ancestor and its descendant overlap BY CONSTRUCTION, because the
          // footprint fold nests one inside the other. Reporting those would
          // bury the pairs an operator can act on under hundreds that mean
          // nothing.
          if (relatives.has([a.pieceKey, b.pieceKey].sort().join(" "))) continue;
          if (!overlapsStrictly(a.footprint, b.footprint)) continue;
          expected.push([a.pieceKey, b.pieceKey].sort().join(" "));
        }
      }
      const reported = laid.overlaps.pairs.map((pair) => [...pair].sort().join(" "));
      expect({ archetype, pairs: JSON.stringify([...reported].sort()) }).toEqual({
        archetype,
        pairs: JSON.stringify([...expected].sort()),
      });
      // And the independent recomputation agrees with the LITERAL, which is
      // what keeps the table honest in both directions.
      expect({ archetype, recomputed: expected.length }).toEqual({
        archetype,
        recomputed: MEASURED_OVERLAP_PAIRS[archetype],
      });
    }
  });

  // BREAK: the scope narrowing above is the one change that could quietly turn
  // UX-5 into "report nothing and pass", because a narrower scope makes BOTH
  // the literal and the recomputation smaller together and neither row would
  // notice. So the quantity the narrowing gave up is asserted as a number: the
  // exhaustive non-ancestor set really is much larger, the reported set really
  // is a strict subset of it, and the difference is the cross-assembly
  // saturation `layout.ts`'s `// ceiling:` marker is answerable for. If a later
  // edit scopes `overlaps` down again, this row says by how much.
  it("gives up exactly the cross-assembly pairs the ceiling marker discloses", () => {
    const grammar = liveGrammar();
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, { archetype });
      const relatives = ancestorPairs(grammar);
      const exhaustive = new Set<string>();
      const crossAssembly = new Set<string>();
      for (let i = 0; i < laid.pieces.length; i += 1) {
        for (let j = i + 1; j < laid.pieces.length; j += 1) {
          const a = laid.pieces[i];
          const b = laid.pieces[j];
          const spelled = [a.pieceKey, b.pieceKey].sort().join(" ");
          if (relatives.has(spelled)) continue;
          if (!overlapsStrictly(a.footprint, b.footprint)) continue;
          exhaustive.add(spelled);
          if (siblingKeyOf(grammar, a.pieceKey) !== siblingKeyOf(grammar, b.pieceKey)) {
            crossAssembly.add(spelled);
          }
        }
      }
      expect({ archetype, exhaustive: exhaustive.size }).toEqual({
        archetype,
        exhaustive: EXHAUSTIVE_OVERLAP_PAIRS[archetype],
      });
      const reported = new Set(laid.overlaps.pairs.map((pair) => [...pair].sort().join(" ")));
      expect({ archetype, reported: reported.size }).toEqual({
        archetype,
        reported: MEASURED_OVERLAP_PAIRS[archetype],
      });
      for (const spelled of reported) {
        expect({ archetype, real: exhaustive.has(spelled) }).toEqual({ archetype, real: true });
      }
      expect({ archetype, dropped: crossAssembly.size }).toEqual({
        archetype,
        dropped: EXHAUSTIVE_OVERLAP_PAIRS[archetype] - MEASURED_OVERLAP_PAIRS[archetype],
      });
      // The thing the narrowing is FOR: the set it drops is the one that grows
      // with the square of the piece count, and it dominates at today's volume.
      expect(crossAssembly.size).toBeGreaterThan(MEASURED_OVERLAP_PAIRS[archetype]);
    }
  });

  it("does not report an ancestor and its descendant, which always overlap", () => {
    // AC-1c — archetype-independent, NO NEW LITERAL: every archetype nests a
    // child frame inside its parent, so this exclusion is a fact about the fold.
    const grammar = liveGrammar();
    const relatives = ancestorPairs(grammar);
    expect(relatives.size).toBeGreaterThan(LIVE_SHAPE.leafCount);
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, { archetype });
      for (const [a, b] of laid.overlaps.pairs) {
        expect({ archetype, related: relatives.has([a, b].sort().join(" ")) }).toEqual({
          archetype,
          related: false,
        });
      }
      // Non-vacuity: the containment the exclusion is about really is present.
      const root = laid.byKey.get(LIVE_SHAPE.rootKey)?.footprint ?? ZERO_BOX;
      const assembly = laid.byKey.get(assemblyKeyFor(14))?.footprint ?? ZERO_BOX;
      expect({ archetype, nested: overlapsStrictly(root, assembly) }).toEqual({
        archetype,
        nested: true,
      });
    }
  });

  it("names only emitted pieces in its pairs, never a hidden one", () => {
    // AC-1c — archetype-independent, NO NEW LITERAL: `hiddenKeys` comes from
    // the collapse set and the parent edges, neither of which an archetype
    // touches, so the one literal here is the existing leaf count.
    const grammar = liveGrammar();
    for (const archetype of ARCHETYPES) {
      const laid = layoutConstruction(grammar, {
        archetype,
        collapsedKeys: [assemblyKeyFor(14)],
      });
      const emitted = new Set(laid.pieces.map((p) => p.pieceKey));
      const hidden = new Set(laid.hiddenKeys);
      expect({ archetype, hidden: hidden.size }).toEqual({
        archetype,
        hidden: LIVE_SHAPE.maxLeafCount,
      });
      for (const [a, b] of laid.overlaps.pairs) {
        expect({ archetype, pair: [a, b], ok: emitted.has(a) && emitted.has(b) }).toEqual({
          archetype,
          pair: [a, b],
          ok: true,
        });
        expect({ archetype, pair: [a, b], hidden: hidden.has(a) || hidden.has(b) }).toEqual({
          archetype,
          pair: [a, b],
          hidden: false,
        });
      }
    }
  });
});
