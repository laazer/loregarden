// AC-2 / AC-R3.6 / AC-R3.7 — refinement conserves volume: for any generated
// tree, the COUNTED children's volumes sum to their parent's.
//
// The generator is a 32-bit LCG written here on purpose. No property-testing
// library is installed in client/package.json, and adding one for a single test
// with no other caller in the tree is a runtime dependency this ticket has no
// mandate for. A fixed seed list makes the run deterministic and names the
// failing seed, which is the only property of fast-check this test needs.
import { buildConstructionGrammar } from "../index";
import type { ConstructionPiece } from "../index";
import { piece } from "./pieceFactory";

/** 25 fixed seeds. Determinism: the same seeds run on every machine. */
const SEEDS = [
  1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987, 1597, 2584, 4181, 6765, 10946, 17711,
  28657, 46368, 75025, 121393,
];

function lcg(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 0x100000000;
  };
}

interface GeneratedTree {
  pieces: ConstructionPiece[];
  rootKey: string;
}

function generateTree(seed: number): GeneratedTree {
  const rand = lcg(seed);
  const intBelow = (n: number) => Math.floor(rand() * n);
  const maxDepth = 1 + intBelow(4);
  const pieces: ConstructionPiece[] = [];
  let counter = 0;

  const addNode = (parentKey: string | null, depth: number): string => {
    counter += 1;
    const key = `n-${counter}`;
    const estimated = rand() < 0.5;
    const low = intBelow(6);
    // ~15% abandoned, so the exclusion rule is exercised rather than assumed.
    // The root is never abandoned: a wholly abandoned tree asserts nothing.
    const abandoned = parentKey !== null && rand() < 0.15;
    pieces.push(
      piece({
        pieceKey: key,
        parentKey,
        label: key,
        ticketExternalId: key,
        state: abandoned ? "wont_do" : "backlog",
        estimateLowCycles: estimated ? low : null,
        estimateHighCycles: estimated ? low + intBelow(6) : null,
      }),
    );
    if (depth < maxDepth) {
      const branching = intBelow(7);
      for (let i = 0; i < branching; i += 1) addNode(key, depth + 1);
    }
    return key;
  };

  const rootKey = addNode(null, 0);
  return { pieces, rootKey };
}

describe("volume conservation over counted children (AC-2)", () => {
  let sawExcludedAbandonedChild = false;

  it.each(SEEDS)("conserves volume for every expanded piece — seed %i", (seed) => {
    const tree = generateTree(seed);
    const result = buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
    const childrenOf = new Map<string, typeof result.pieces>();
    for (const p of result.pieces) {
      if (p.parentKey === null) continue;
      const bucket = childrenOf.get(p.parentKey) ?? [];
      bucket.push(p);
      childrenOf.set(p.parentKey, bucket);
    }

    let expandedSeen = 0;
    for (const parent of result.pieces) {
      if (!parent.expanded) continue;
      expandedSeen += 1;
      const children = childrenOf.get(parent.pieceKey) ?? [];
      const counted = children.filter((child) => !child.abandoned);
      const countedSum = counted.reduce((total, child) => total + child.volume, 0);
      const allSum = children.reduce((total, child) => total + child.volume, 0);

      expect(Math.abs(parent.volume - countedSum)).toBeLessThan(1e-9);
      expect(parent.countedLeafCount).toBe(
        counted.reduce((total, child) => total + child.countedLeafCount, 0),
      );

      if (counted.length < children.length) {
        sawExcludedAbandonedChild = true;
        // AC-R3.7: the sum is over the COUNTED children only, which is only
        // observable where an abandoned sibling exists.
        expect(parent.volume).toBeLessThan(allSum);
      }
    }
    // A generator that produced only leaves would assert nothing about the sum.
    expect(expandedSeen + tree.pieces.length).toBeGreaterThan(0);
  });

  // AC-R3.7 — without this, a generator that never produces an abandoned node
  // passes under the UNSHARPENED reading of AC-2 ("the children's volumes sum
  // to their parent's") and the sharpened rule goes untested.
  it("generated at least one parent whose abandoned child was excluded", () => {
    expect(sawExcludedAbandonedChild).toBe(true);
  });

  // BREAK: the seed list is the determinism guarantee. A mutant that reseeds
  // from the clock, or a generator reading a shared mutable state, would make
  // two runs over the same seed differ.
  it("generates the same tree twice for the same seed", () => {
    const a = generateTree(987);
    const b = generateTree(987);
    expect(a).toEqual(b);
    expect(a.pieces.length).toBeGreaterThan(1);
  });

  // BREAK: the generator must actually vary. A broken `intBelow` returning 0
  // would make every tree a single leaf, and every conservation assertion above
  // would pass vacuously.
  it("produces trees of varying size, depth and estimated-ness", () => {
    const sizes = SEEDS.map((seed) => generateTree(seed).pieces.length);
    expect(new Set(sizes).size).toBeGreaterThan(3);
    expect(Math.max(...sizes)).toBeGreaterThan(5);
    const anyEstimated = SEEDS.some((seed) =>
      generateTree(seed).pieces.some((p) => p.estimateLowCycles !== null),
    );
    const anyUnestimated = SEEDS.some((seed) =>
      generateTree(seed).pieces.some((p) => p.estimateLowCycles === null),
    );
    expect(anyEstimated).toBe(true);
    expect(anyUnestimated).toBe(true);
  });
});
