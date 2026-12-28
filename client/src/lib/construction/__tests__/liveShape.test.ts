// AC-7 / R9 — real data, not a fixture. Measured read-only on the live database
// 2026-12-09: 0 of 3,887 tickets carry an estimate, 0 are is_conceptual, 5 are
// kind scaffold; the largest initiative subtree (init-tinkercg-build-1) is 292
// SUBTREE pieces at depth 2 with 14 direct assemblies holding 6, 6, 6, 7, 7, 9,
// 10, 12, 17, 19, 23, 27, 64, 65 leaves, and the state mix below.
//
// Migrated with lg-construction-view-2894's UX-3, which corrected
// `buildLiveShapeTree()` from a 1…13-then-186 distribution that matches no live
// initiative. Every count below moved with the fixture in that same change; the
// spread restated here is the MEASURED 10.8x on identical evidence, not the old
// 186x that the wrong distribution produced.
//
// A three-node fixture is explicitly not sufficient evidence for any criterion
// on this ticket, so every criterion whose behaviour is only visible at volume
// is asserted here as well as in its focused unit test.
import {
  COLOR_SLOT_TOKENS,
  GRAMMAR_PROPERTY_KEYS,
  UNESTIMATED_VOLUME,
  buildConstructionGrammar,
} from "../index";
import type { ConstructionGrammarResult, ConstructionPieceGrammar } from "../index";
import { LIVE_SHAPE, assemblyKeyFor, buildLiveShapeTree, leavesInAssembly } from "./pieceFactory";

function build(): ConstructionGrammarResult {
  const tree = buildLiveShapeTree();
  return buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
}

function distinct<T>(values: T[]): number {
  return new Set(values).size;
}

describe("the live-shape tree (AC-R9.1)", () => {
  const tree = buildLiveShapeTree();

  it("reproduces the measured shape, so the fixture cannot drift unnoticed", () => {
    expect(tree.pieces).toHaveLength(LIVE_SHAPE.pieceCount);
    expect(tree.pieces.filter((p) => p.parentKey === LIVE_SHAPE.rootKey)).toHaveLength(
      LIVE_SHAPE.assemblyCount,
    );
    expect(LIVE_SHAPE.assemblyCount).toBeGreaterThanOrEqual(14);
    expect(LIVE_SHAPE.subtreePieceCount).toBeGreaterThanOrEqual(291);
    // The two counts are different facts and are asserted as such: 292 live
    // subtree pieces, 293 rows once the root they hang from is included.
    expect(LIVE_SHAPE.pieceCount).toBe(LIVE_SHAPE.subtreePieceCount + 1);
    expect(LIVE_SHAPE.subtreePieceCount).toBe(
      LIVE_SHAPE.assemblyCount + LIVE_SHAPE.leafCount,
    );
  });

  // The mix is measured over the 292 SUBTREE pieces, so the root is counted
  // separately rather than folded into backlog — the conflation that left the
  // old fixture recording five counts that summed to 292 beside a 291 it also
  // named.
  it("carries the measured state mix verbatim over the subtree, root excluded", () => {
    const counts: Record<string, number> = {};
    for (const p of tree.pieces) {
      if (p.pieceKey === LIVE_SHAPE.rootKey) continue;
      counts[p.state] = (counts[p.state] ?? 0) + 1;
    }
    expect(counts).toEqual({ ...LIVE_SHAPE.states });
    const total = Object.values(LIVE_SHAPE.states).reduce((a, b) => a + b, 0);
    expect(total).toBe(LIVE_SHAPE.subtreePieceCount);
    expect(tree.pieces.find((p) => p.pieceKey === LIVE_SHAPE.rootKey)?.state).toBe("backlog");
  });

  // BREAK: the wont_do block is INSIDE the 64-leaf assembly 13 on purpose. Under
  // the corrected distribution the eight smallest assemblies hold 6…12 leaves,
  // so a contiguous 16-leaf abandoned block low in the flat index would wholly
  // abandon at least one assembly; `rollUpVolume` then gives that assembly its
  // own mass of 1 as a childless piece and the root identity below breaks by
  // exactly the number of wholly abandoned assemblies. The old fixture avoided
  // this by luck, so nothing asserted it.
  it("leaves no assembly wholly abandoned, so the root volume identity holds", () => {
    const abandonedByParent = new Map<string, number>();
    const leavesByParent = new Map<string, number>();
    for (const p of tree.pieces) {
      if (p.parentKey === null || p.parentKey === LIVE_SHAPE.rootParentKey) continue;
      if (p.parentKey === LIVE_SHAPE.rootKey) continue;
      leavesByParent.set(p.parentKey, (leavesByParent.get(p.parentKey) ?? 0) + 1);
      if (p.state === "wont_do") {
        abandonedByParent.set(p.parentKey, (abandonedByParent.get(p.parentKey) ?? 0) + 1);
      }
    }
    expect(leavesByParent.size).toBe(LIVE_SHAPE.assemblyCount);
    for (const [assemblyKey, leaves] of leavesByParent) {
      expect(abandonedByParent.get(assemblyKey) ?? 0).toBeLessThan(leaves);
    }
    // Non-vacuity: at least one assembly really does hold abandoned leaves.
    expect(abandonedByParent.size).toBeGreaterThan(0);
  });

  it("has every piece unestimated and none conceptual, as on live data", () => {
    for (const p of tree.pieces) {
      expect(p.estimateLowCycles).toBeNull();
      expect(p.estimateHighCycles).toBeNull();
      expect(p.isConceptual).toBe(false);
    }
  });

  it("distributes leaves unevenly, so the weight trap is present in the fixture", () => {
    const leafCounts = Array.from({ length: LIVE_SHAPE.assemblyCount }, (_unused, i) =>
      leavesInAssembly(i + 1),
    );
    expect(leafCounts.reduce((a, b) => a + b, 0)).toBe(LIVE_SHAPE.leafCount);
    expect(distinct(leafCounts)).toBe(LIVE_SHAPE.distinctLeafCounts);
    expect(Math.min(...leafCounts)).toBe(LIVE_SHAPE.minLeafCount);
    expect(Math.max(...leafCounts)).toBe(LIVE_SHAPE.maxLeafCount);
    // Ascending by index, as measured, so a reader of one index knows the order.
    expect([...leafCounts].sort((a, b) => a - b)).toEqual(leafCounts);
    // The measured spread, 10.8x on identical evidence. The old 186x came from
    // a distribution no live initiative has.
    expect(LIVE_SHAPE.maxLeafCount / LIVE_SHAPE.minLeafCount).toBeCloseTo(10.8, 1);
    expect(LIVE_SHAPE.largestAssemblyLeafShare).toBeLessThan(0.25);
  });

  it("parents every piece inside the set", () => {
    const keys = new Set(tree.pieces.map((p) => p.pieceKey));
    expect(keys.size).toBe(LIVE_SHAPE.pieceCount);
    for (const p of tree.pieces) {
      if (p.pieceKey === tree.rootKey) continue;
      expect(keys.has(p.parentKey ?? "")).toBe(true);
    }
  });

  // The shape the defect hid: a real subtree root is reached by drilling into
  // it, so its own parent is the piece above and is NOT in the handed set. With
  // `parentKey: null` this tree was the one shape that needs no `rootKey`, and
  // AC-7's 292 pieces proved nothing about the case live data is always in.
  it("gives the root a parent outside the handed set, as live data does", () => {
    const root = tree.pieces.find((p) => p.pieceKey === tree.rootKey);
    expect(root?.parentKey).toBe(LIVE_SHAPE.rootParentKey);
    expect(tree.pieces.map((p) => p.pieceKey)).not.toContain(LIVE_SHAPE.rootParentKey);
  });

  it("is deterministic: two builds are deeply equal", () => {
    expect(buildLiveShapeTree()).toEqual(buildLiveShapeTree());
  });
});

describe("the grammar over the live-shape tree (AC-R9.2 – AC-R9.5)", () => {
  // Built in beforeAll, not in the describe body: a grammar that throws at
  // build time would otherwise fail the whole file at collection and take the
  // fixture's own assertions down with it.
  let result: ConstructionGrammarResult;
  let byKey: ConstructionGrammarResult["byKey"];
  let leaves: ConstructionPieceGrammar[];
  let assemblies: ConstructionPieceGrammar[];

  beforeAll(() => {
    result = build();
    byKey = result.byKey;
    leaves = result.pieces.filter((p) => p.depth === 2);
    assemblies = result.pieces.filter((p) => p.depth === 1);
  });

  it("emits one grammar piece per input piece at depth 0, 1, 2", () => {
    expect(result.pieces).toHaveLength(LIVE_SHAPE.pieceCount);
    expect(assemblies).toHaveLength(LIVE_SHAPE.assemblyCount);
    expect(leaves).toHaveLength(LIVE_SHAPE.leafCount);
    expect(Math.max(...result.pieces.map((p) => p.depth))).toBe(2);
  });

  // AC-R9.2 — non-degeneracy. The two single-valued cases are asserted as
  // EXACTLY that set rather than as a count, so "it degenerated to one value"
  // and "it is correctly uniform on today's data" cannot be confused.
  it("does not degenerate to one uniform value per property", () => {
    expect(distinct(result.pieces.map((p) => p.colorSlot))).toBe(COLOR_SLOT_TOKENS.length);
    expect(distinct(result.pieces.map((p) => p.lifecycle))).toBeGreaterThanOrEqual(3);
    expect(distinct(result.pieces.map((p) => p.volume))).toBeGreaterThanOrEqual(3);
    expect(distinct(result.pieces.map((p) => p.fillOpacity))).toBeGreaterThanOrEqual(3);
  });

  it("is correctly uniform where today's data is uniform", () => {
    expect(new Set(result.pieces.map((p) => p.volumeBasis))).toEqual(new Set(["unestimated"]));
    expect(new Set(result.pieces.map((p) => p.resolution))).toEqual(new Set(["declared"]));
  });

  // AC-R9.3
  it("counts the states the four-value lifecycle has no slot for", () => {
    expect(result.pieces.filter((p) => p.abandoned)).toHaveLength(LIVE_SHAPE.states.wont_do);
    expect(result.pieces.filter((p) => p.held)).toHaveLength(LIVE_SHAPE.states.blocked);
    for (const p of result.pieces.filter((p) => p.held)) {
      expect(p.heldReason).not.toBeNull();
      expect((p.heldReason ?? "").length).toBeGreaterThan(0);
    }
  });

  it("floats nothing, because every piece has a parent inside the set", () => {
    expect(result.floatingKeys).toEqual([]);
    expect(result.pieces.filter((p) => p.floating)).toHaveLength(0);
    // Including the root, whose own parent is outside the set: `rootKey` is what
    // exempts it, and it must beat parent_missing to do so.
    expect(result.byKey.get(LIVE_SHAPE.rootKey)?.floatingReason).toBeNull();
    expect(result.rootKey).toBe(LIVE_SHAPE.rootKey);
    expect(result.unresolvedRootKey).toBeNull();
  });

  // The measured consequence of losing the root: not a missing label but a
  // collapsed structure, which is why an unresolvable rootKey is named.
  it("collapses to one assembly on one colour slot when the root is lost", () => {
    const tree = buildLiveShapeTree();
    const lost = buildConstructionGrammar({ pieces: tree.pieces, rootKey: "no-such-root" });
    expect(lost.unresolvedRootKey).toBe("no-such-root");
    expect(new Set(lost.pieces.map((p) => p.assemblyKey)).size).toBe(1);
    expect(new Set(lost.pieces.map((p) => p.colorSlot)).size).toBe(1);
    // Against 15 assemblies and all 5 slots with the real key.
    expect(new Set(result.pieces.map((p) => p.assemblyKey)).size).toBe(
      LIVE_SHAPE.assemblyCount + 1,
    );
    expect(new Set(result.pieces.map((p) => p.colorSlot)).size).toBe(COLOR_SLOT_TOKENS.length);
  });

  it("draws every unestimated mass unfilled and keeps every silhouette", () => {
    for (const p of result.pieces) {
      expect(p.fill).toBe("hatched");
      expect(p.outline).toBe("solid");
      expect(p.strokeOpacity).toBe(1);
    }
  });

  it("flags the five scaffolding pieces and nothing else", () => {
    expect(result.pieces.filter((p) => p.scaffold)).toHaveLength(LIVE_SHAPE.scaffoldCount);
  });

  it("reports the lifecycle mix the delivery state implies", () => {
    const counts: Record<string, number> = {};
    for (const p of result.pieces) counts[p.lifecycle] = (counts[p.lifecycle] ?? 0) + 1;
    expect(counts.validated).toBe(LIVE_SHAPE.validatedCount);
    expect(counts.implemented).toBe(LIVE_SHAPE.implementedCount);
    expect(counts.started).toBe(LIVE_SHAPE.states.in_progress);
    // Everything else is planned: 83% of the structure, which is why no opacity
    // value goes below 0.45.
    expect(counts.planned).toBeGreaterThan(result.pieces.length / 2);
  });

  // AC-R9.4 — conservation at volume, with the 16 abandoned pieces excluded.
  it("conserves volume over counted children for every assembly and the root", () => {
    const childrenOf = new Map<string, ConstructionPieceGrammar[]>();
    for (const p of result.pieces) {
      if (p.parentKey === null) continue;
      const bucket = childrenOf.get(p.parentKey) ?? [];
      bucket.push(p);
      childrenOf.set(p.parentKey, bucket);
    }
    let checked = 0;
    for (const parent of [...assemblies, byKey.get(LIVE_SHAPE.rootKey)!]) {
      const children = childrenOf.get(parent.pieceKey) ?? [];
      const counted = children.filter((c) => !c.abandoned);
      expect(parent.expanded).toBe(true);
      expect(parent.volume).toBeCloseTo(
        counted.reduce((total, c) => total + c.volume, 0),
        9,
      );
      expect(parent.countedLeafCount).toBe(
        counted.reduce((total, c) => total + c.countedLeafCount, 0),
      );
      if (counted.length < children.length) {
        expect(parent.volume).toBeLessThan(children.reduce((total, c) => total + c.volume, 0));
      }
      checked += 1;
    }
    expect(checked).toBe(LIVE_SHAPE.assemblyCount + 1);
  });

  it("gives the root the counted leaf mass of the whole subtree", () => {
    const root = byKey.get(LIVE_SHAPE.rootKey);
    expect(root?.volume).toBe(LIVE_SHAPE.countedLeafCount);
    expect(root?.countedLeafCount).toBe(LIVE_SHAPE.countedLeafCount);
    expect(LIVE_SHAPE.countedLeafCount).toBe(LIVE_SHAPE.leafCount - LIVE_SHAPE.states.wont_do);
  });

  it("gives every leaf the named default volume", () => {
    for (const leaf of leaves) {
      expect(leaf.volume).toBe(UNESTIMATED_VOLUME);
      expect(leaf.countedLeafCount).toBe(1);
      expect(leaf.expanded).toBe(false);
      expect(leaf.ownEstimateVolume).toBeNull();
    }
  });

  // The weight trap, at volume: two assemblies on identical evidence (every
  // leaf unestimated) differ by 186x in drawn mass and not at all in resolution.
  it("discloses the weight trap instead of hiding it", () => {
    const smallest = byKey.get(assemblyKeyFor(1));
    const largest = byKey.get(assemblyKeyFor(14));
    expect(smallest?.volume).toBe(LIVE_SHAPE.minLeafCount);
    expect(largest?.volume).toBe(leavesInAssembly(14));
    expect(leavesInAssembly(14)).toBe(LIVE_SHAPE.maxLeafCount);
    expect(smallest?.resolution).toBe(largest?.resolution);
    expect(smallest?.volumeBasis).toBe(largest?.volumeBasis);
    expect(smallest?.countedLeafCount).not.toBe(largest?.countedLeafCount);
  });

  // AC-R9.5 — the exact-key-set assertion, over all 293 pieces.
  it("emits exactly the named property keys for every piece", () => {
    for (const p of result.pieces) {
      expect(Object.keys(p)).toEqual([...GRAMMAR_PROPERTY_KEYS]);
    }
  });

  it("groups every leaf under its own assembly's colour slot", () => {
    for (const assembly of assemblies) {
      const slot = assembly.colorSlot;
      for (const leaf of leaves.filter((l) => l.assemblyKey === assembly.pieceKey)) {
        expect(leaf.colorSlot).toBe(slot);
        expect(leaf.colorToken).toBe(COLOR_SLOT_TOKENS[slot]);
      }
    }
  });

  // BREAK: at 293 pieces a quadratic ancestor walk or a per-piece rebuild is
  // still fast, but a result that is not referentially transparent at volume
  // (an accumulated Map reused across calls) shows up here and nowhere else.
  it("returns a deeply equal result on a second build", () => {
    expect(build()).toEqual(result);
  });

  it("resolves every key, losing no piece to a collision", () => {
    expect(byKey.size).toBe(result.pieces.length);
  });
});
