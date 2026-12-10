// AC-2 — appending a leaf and splitting a leaf in place move NOTHING else.
//
// This is the ticket's title and the one property every other criterion is
// arranged around, so it is a property family over seeded generated trees
// rather than a handful of hand-built cases.
//
// The precedent, and its stated reasons, is
// `volumeConservation.property.test.ts`: a hand-rolled 32-bit LCG over a fixed
// seed list, because no property-testing library is installed and adding a
// runtime dependency for one test file has no mandate here. Two further rules
// it records are followed exactly:
//
//   1. ONE LITERAL `it` NAME per family. An `it.each` name is built at runtime
//      and the criterion gate, which finds a test by scanning for its literal
//      name, reported four such names `not found` on this very directory. The
//      seed loop lives inside the body and every failure names its seed.
//   2. Each premise is computed INSIDE its own test body with no module-level
//      state. The gate reruns a named test alone, so a premise a sibling test
//      set is no premise at all.
//
// A4 — every family runs with `supporting: []`, which is also the shipping
// configuration under UX-7. A supporting edge is permitted to move pieces
// downstream of it inside the same assembly; that is AC-4's point and the one
// exception, and it is asserted there rather than excluded from here silently.
import { buildConstructionGrammar, layoutConstruction } from "../index";
import type { ConstructionGrammarResult, ConstructionPiece, PiecePlacement } from "../index";
import { piece } from "./pieceFactory";
import {
  boundingBox,
  childrenByParent,
  contains,
  depthsOf,
  generateTree,
  leafKeysOf,
  ownBoxOf,
} from "./layoutHelpers";
import type { GeneratedTree } from "./layoutHelpers";

/** 25 fixed seeds, the same list `volumeConservation.property.test.ts` uses. */
const SEEDS = [
  1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987, 1597, 2584, 4181, 6765, 10946, 17711,
  28657, 46368, 75025, 121393,
];

const NO_SUPPORT = { supporting: [] as const, collapsedKeys: [] as const };

interface Laid {
  grammar: ConstructionGrammarResult;
  byKey: Map<string, PiecePlacement>;
  order: string[];
}

function lay(pieces: readonly ConstructionPiece[], rootKey: string): Laid {
  const grammar = buildConstructionGrammar({ pieces: [...pieces], rootKey });
  const layout = layoutConstruction(grammar, NO_SUPPORT);
  return {
    grammar,
    byKey: new Map(layout.pieces.map((p) => [p.pieceKey, p])),
    order: layout.pieces.map((p) => p.pieceKey),
  };
}

/** Proper ancestors of `key`, read off the input edges, root included. */
function properAncestorsOf(pieces: readonly ConstructionPiece[], key: string): Set<string> {
  const parentOf = new Map(pieces.map((p) => [p.pieceKey, p.parentKey]));
  const out = new Set<string>();
  let current = parentOf.get(key) ?? null;
  while (current !== null && parentOf.has(current) && !out.has(current)) {
    out.add(current);
    current = parentOf.get(current) ?? null;
  }
  return out;
}

/** `key` and every descendant of it, read off the input edges. */
function subtreeKeysOf(pieces: readonly ConstructionPiece[], key: string): Set<string> {
  const childrenOf = new Map<string, string[]>();
  for (const p of pieces) {
    if (p.parentKey === null) continue;
    const bucket = childrenOf.get(p.parentKey) ?? [];
    bucket.push(p.pieceKey);
    childrenOf.set(p.parentKey, bucket);
  }
  const out = new Set<string>([key]);
  const pending = [key];
  while (pending.length > 0) {
    const next = pending.pop();
    if (next === undefined) continue;
    for (const child of childrenOf.get(next) ?? []) {
      if (out.has(child)) continue;
      out.add(child);
      pending.push(child);
    }
  }
  return out;
}

/** The parent in the generated tree that an append is directed at, by seed. */
function appendTargetOf(tree: GeneratedTree): string | null {
  const children = childrenByParent(tree);
  if (children.size === 0) return null;
  // The parent with the MOST children, ties broken by key: deterministic, and it
  // is the case AC-2's non-vacuity row asks for (an assembly already holding
  // ten or more children is where an unstable rule shows the most movement).
  return [...children.entries()].sort(
    (a, b) => b[1].length - a[1].length || (a[0] < b[0] ? -1 : 1),
  )[0][0];
}

/** The deepest leaf, ties broken by key: the split target, deterministically. */
function splitTargetOf(tree: GeneratedTree): string | null {
  const depths = depthsOf(tree);
  const leaves = leafKeysOf(tree).filter((key) => key !== tree.rootKey);
  if (leaves.length === 0) return null;
  return [...leaves].sort(
    (a, b) => (depths.get(b) ?? 0) - (depths.get(a) ?? 0) || (a < b ? -1 : 1),
  )[0];
}

function appendedLeafUnder(parentKey: string): ConstructionPiece {
  return piece({
    pieceKey: `appended-under-${parentKey}`,
    parentKey,
    label: "Appended leaf",
    ticketExternalId: `lg-appended-${parentKey}`,
  });
}

function splitChildrenOf(leafKey: string, count: number): ConstructionPiece[] {
  return Array.from({ length: count }, (_unused, i) =>
    piece({
      pieceKey: `${leafKey}-split-${i + 1}`,
      parentKey: leafKey,
      label: `Split child ${i + 1}`,
      ticketExternalId: `lg-split-${leafKey}-${i + 1}`,
    }),
  );
}

/**
 * The four AC-2 assertions, run for one before/after pair.
 *
 * Returns how many proper ancestors took the VOLUME-DECREASE branch of (b), so
 * a caller can assert the exception was exercised rather than trusted. An
 * exception nothing reaches is indistinguishable from a hole.
 */
function assertNothingElseMoved(
  before: Laid,
  after: Laid,
  beforePieces: readonly ConstructionPiece[],
  afterPieces: readonly ConstructionPiece[],
  changedKeys: readonly string[],
  seed: number,
): number {
  const ancestors = new Set<string>();
  for (const key of changedKeys) {
    for (const ancestor of properAncestorsOf(afterPieces, key)) ancestors.add(ancestor);
  }
  const changed = new Set(changedKeys);

  // (a) every other piece is byte-identical in BOTH position and footprint.
  let unchangedChecked = 0;
  for (const [key, placement] of before.byKey) {
    if (changed.has(key) || ancestors.has(key)) continue;
    const now = after.byKey.get(key);
    // The seed and the key travel WITH the assertion, so a property failure
    // names the tree it came from instead of a bare "Received: false".
    expect({ seed, key, emitted: now !== undefined }).toEqual({ seed, key, emitted: true });
    expect({ seed, key, json: JSON.stringify(now?.position) }).toEqual({
      seed,
      key,
      json: JSON.stringify(placement.position),
    });
    expect({ seed, key, json: JSON.stringify(now?.footprint) }).toEqual({
      seed,
      key,
      json: JSON.stringify(placement.footprint),
    });
    unchangedChecked += 1;
  }
  // Every pair must constrain SOMETHING, or the family is vacuous per seed.
  expect(unchangedChecked).toBeGreaterThan(0);

  // (b) POSITION stability is unconditional, and it is asserted for every proper
  // ancestor rather than inferred from (a) having skipped them: an anchor does
  // not move, so no piece other than the changed one moves, ever.
  //
  // The FOOTPRINT claim is conditional, and this change names the condition
  // instead of leaving it as a hole. Each ancestor's new footprint contains its
  // previous one and never shrinks PROVIDED the grammar's `volume` for that
  // piece did not decrease. An in-place split CAN decrease it, and that is
  // `volume.ts`'s existing rule rather than this module's: `rollUpVolume` is
  // never renormalised to the parent's own estimate, so splitting an ESTIMATED
  // leaf into children whose summed volume falls below its own estimate midpoint
  // lowers its volume and shrinks its own box, which is part of the footprint
  // union. Round 2 of this spec asserted the unconditional claim "by
  // construction" on the grounds that anchor-fixed origins mean boxes only grow;
  // the origin half is sound and the footprint half is false, because a
  // footprint also contains the piece's OWN box.
  //
  // For a piece whose volume DID fall, the exception is asserted positively, so
  // it discloses a real fact about the data — a split into smaller children
  // reduces believed mass — rather than excusing a moving piece: the origin is
  // byte-identical, the own box is exactly the square of side `sqrt(volume)` at
  // that origin, and everything the old footprint covered is still covered once
  // the own box it gave up is added back. Nothing else is allowed to change.
  // The pieces whose believed mass FELL. Measured, rather than assumed to be
  // the split leaf alone: a split that lowers a leaf's volume lowers it for
  // every proper ancestor up to the root by the same amount, because
  // `rollUpVolume` sums counted children. Seed 233 splits leaf `g-10` (own
  // estimate 6) into two unestimated children and the chain drops together —
  // g-10 6 -> 2, g-8 9 -> 5, g-1 18.5 -> 14.5. So an ancestor's footprint can
  // shrink for a reason that is NOT its own box: a counted descendant's own box
  // shrank and the fold carried it up.
  const decreasedKeys = new Set<string>();
  for (const [key] of before.byKey) {
    const wasVolume = before.grammar.byKey.get(key)?.volume;
    const nowVolume = after.grammar.byKey.get(key)?.volume;
    if (wasVolume === undefined || nowVolume === undefined) continue;
    if (nowVolume < wasVolume - 1e-9) decreasedKeys.add(key);
  }

  // Unconditional for every such piece, and asserted BEFORE the footprint
  // exception is allowed to add anything back: losing mass is not permission to
  // move. Without this row the restoration below could excuse a moved piece.
  for (const key of decreasedKeys) {
    const was = before.byKey.get(key);
    const now = after.byKey.get(key);
    if (was === undefined || now === undefined) continue;
    expect({ seed, key, json: JSON.stringify(now.position) }).toEqual({
      seed,
      key,
      json: JSON.stringify(was.position),
    });
    // And the own box is exactly the square of side `sqrt(volume)` at that
    // origin, strictly smaller than it was: the shrink is the data's, not a
    // rounding artefact the layout introduced.
    const nowVolume = after.grammar.byKey.get(key)?.volume ?? 0;
    const wasVolume = before.grammar.byKey.get(key)?.volume ?? 0;
    expect({ seed, key, side: ownBoxOf(now, nowVolume).width }).toEqual({
      seed,
      key,
      side: Math.sqrt(nowVolume),
    });
    expect(ownBoxOf(now, nowVolume).width).toBeLessThan(Math.sqrt(wasVolume));
  }

  let volumeDecreased = 0;
  for (const ancestorKey of ancestors) {
    const was = before.byKey.get(ancestorKey);
    const now = after.byKey.get(ancestorKey);
    if (was === undefined || now === undefined) continue;

    // Unconditional, for every proper ancestor: the origin does not move.
    expect({ seed, ancestorKey, json: JSON.stringify(now.position) }).toEqual({
      seed,
      ancestorKey,
      json: JSON.stringify(was.position),
    });

    const subtree = subtreeKeysOf(afterPieces, ancestorKey);
    const withdrawn = [...decreasedKeys].filter((key) => subtree.has(key));
    if (withdrawn.length === 0) {
      expect({ seed, ancestorKey, contained: contains(now.footprint, was.footprint) }).toEqual({
        seed,
        ancestorKey,
        contained: true,
      });
      expect(now.footprint.width).toBeGreaterThanOrEqual(was.footprint.width - 1e-9);
      expect(now.footprint.height).toBeGreaterThanOrEqual(was.footprint.height - 1e-9);
      continue;
    }

    volumeDecreased += 1;
    // The conditional claim, stated precisely: everything the old footprint
    // covered is still covered once the mass the DATA withdrew is added back —
    // the old own boxes of the pieces in this ancestor's own subtree whose
    // volume fell, and nothing else. Scoped to the subtree, because a strict
    // ancestor's own box is larger and would mask a real shrink here.
    const restored = boundingBox([
      now.footprint,
      ...withdrawn.map((key) => {
        const placement = before.byKey.get(key);
        const volume = before.grammar.byKey.get(key)?.volume ?? 0;
        return placement === undefined
          ? { x: 0, y: 0, width: 0, height: 0 }
          : ownBoxOf(placement, volume);
      }),
    ]);
    expect({ seed, ancestorKey, contained: contains(restored, was.footprint) }).toEqual({
      seed,
      ancestorKey,
      contained: true,
    });
  }

  // (d) the relative back-to-front order of any two PRE-EXISTING pieces is
  // unchanged, so -2896's DOM control order is stable under append.
  const preExisting = new Set(beforePieces.map((p) => p.pieceKey));
  const beforeOrder = before.order.filter((key) => preExisting.has(key));
  const afterOrder = after.order.filter((key) => preExisting.has(key));
  expect(afterOrder).toEqual(beforeOrder);

  return volumeDecreased;
}

describe("appending a leaf (AC-2)", () => {
  it("moves nothing but the new leaf and its proper ancestors, over 25 seeds", () => {
    let seedsExercised = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = appendTargetOf(tree);
      if (target === null) continue;
      const appended = appendedLeafUnder(target);
      const after = [...tree.pieces, appended];
      const decreased = assertNothingElseMoved(
        lay(tree.pieces, tree.rootKey),
        lay(after, tree.rootKey),
        tree.pieces,
        after,
        [appended.pieceKey],
        seed,
      );
      // An APPEND can only add mass: the appended leaf is unestimated and
      // carries volume 1, which every ancestor's counted sum takes on. So the
      // volume-decrease branch of (b) must never fire here, and the footprint
      // claim is unconditional for this half of AC-2. The conditional half
      // belongs to the split alone, which is where it is exercised.
      expect({ seed, decreased }).toEqual({ seed, decreased: 0 });
      seedsExercised += 1;
    }
    expect(seedsExercised).toBeGreaterThan(0);
  });

  // BREAK: appending at the END of the array is the easy case for any
  // order-dependent fold. Appending at the FRONT, and in the middle, is the one
  // that catches it — and it must give the same answer as appending at the end.
  it("gives the same layout wherever the new leaf sits in the input array", () => {
    let seedsExercised = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = appendTargetOf(tree);
      if (target === null) continue;
      const appended = appendedLeafUnder(target);
      const atEnd = JSON.stringify(
        layoutConstruction(
          buildConstructionGrammar({ pieces: [...tree.pieces, appended], rootKey: tree.rootKey }),
          NO_SUPPORT,
        ),
      );
      const atFront = JSON.stringify(
        layoutConstruction(
          buildConstructionGrammar({ pieces: [appended, ...tree.pieces], rootKey: tree.rootKey }),
          NO_SUPPORT,
        ),
      );
      const middle = Math.floor(tree.pieces.length / 2);
      const inMiddle = JSON.stringify(
        layoutConstruction(
          buildConstructionGrammar({
            pieces: [...tree.pieces.slice(0, middle), appended, ...tree.pieces.slice(middle)],
            rootKey: tree.rootKey,
          }),
          NO_SUPPORT,
        ),
      );
      expect(atFront).toBe(atEnd);
      expect(inMiddle).toBe(atEnd);
      seedsExercised += 1;
    }
    expect(seedsExercised).toBeGreaterThan(0);
  });
});

describe("splitting a leaf in place (AC-2)", () => {
  it("moves nothing but the split leaf and its proper ancestors, over 25 seeds", () => {
    let seedsExercised = 0;
    let decreasesSeen = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      const children = splitChildrenOf(target, 1 + (seed % 4));
      const after = [...tree.pieces, ...children];
      decreasesSeen += assertNothingElseMoved(
        lay(tree.pieces, tree.rootKey),
        lay(after, tree.rootKey),
        tree.pieces,
        after,
        [target, ...children.map((c) => c.pieceKey)],
        seed,
      );
      seedsExercised += 1;
    }
    expect(seedsExercised).toBeGreaterThan(0);
    // Non-vacuity for the ONE conditional in all of AC-2: at least one seed
    // really did reach the volume-decrease branch. A condition no input
    // satisfies is not an exception, it is a hole, and it would pass this family
    // whether the branch asserted anything or nothing at all.
    expect(decreasesSeen).toBeGreaterThan(0);
  });

  // AC-2(c) — the split leaf's own footprint is the bounding box of its own box
  // and its new children's footprints, which is the fold AC-3 then relies on.
  //
  // Stated as the bounding box of the piece's OWN box together with the
  // children's footprints, not of the children's footprints alone: §4 defines an
  // assembly's footprint as its children's bounding box UNIONED WITH its own
  // box, and a mass-carrying piece whose own box were dropped from the union
  // would shrink below its own volume.
  it("gives the split leaf the bounding box of its own box and its new children", () => {
    let parentsChecked = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      const children = splitChildrenOf(target, 1 + (seed % 4));
      const after = lay([...tree.pieces, ...children], tree.rootKey);
      const parent = after.byKey.get(target);
      const parentGrammar = after.grammar.byKey.get(target);
      if (parent === undefined || parentGrammar === undefined) continue;
      const childBoxes = children
        .map((c) => after.byKey.get(c.pieceKey))
        .filter((p): p is PiecePlacement => p !== undefined)
        .filter((p) => {
          const g = after.grammar.byKey.get(p.pieceKey);
          // Counted children only: an abandoned child is excluded by the same
          // rule `volume.ts` already uses. None of the split children is
          // abandoned, so this is an identity here and a guard against a
          // generator change.
          return g !== undefined && !g.abandoned;
        })
        .map((p) => p.footprint);
      expect(childBoxes.length).toBeGreaterThan(0);
      const expected = boundingBox([ownBoxOf(parent, parentGrammar.volume), ...childBoxes]);
      expect(parent.footprint.x).toBeCloseTo(expected.x, 9);
      expect(parent.footprint.y).toBeCloseTo(expected.y, 9);
      expect(parent.footprint.width).toBeCloseTo(expected.width, 9);
      expect(parent.footprint.height).toBeCloseTo(expected.height, 9);
      parentsChecked += 1;
    }
    expect(parentsChecked).toBeGreaterThan(0);
  });

  // BREAK: a split that drops the leaf's mass would let the parent SHRINK while
  // still containing its children. (b) above is asserted on ancestors of the
  // change; the split leaf itself is the change, so its own non-shrinking is
  // asserted here or nowhere.
  //
  // Conditional on the same named condition as (b), and for the same reason:
  // where the grammar's `volume` for the split leaf FELL, its own box side fell
  // with it and the footprint can shrink. What is unconditional, and asserted
  // for every seed either way, is that the ORIGIN does not move.
  it("never shrinks the split leaf's own footprint", () => {
    let checked = 0;
    let decreasesSeen = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      const children = splitChildrenOf(target, 1 + (seed % 4));
      const beforeLaid = lay(tree.pieces, tree.rootKey);
      const afterLaid = lay([...tree.pieces, ...children], tree.rootKey);
      const was = beforeLaid.byKey.get(target);
      const now = afterLaid.byKey.get(target);
      const wasVolume = beforeLaid.grammar.byKey.get(target)?.volume;
      const nowVolume = afterLaid.grammar.byKey.get(target)?.volume;
      if (was === undefined || now === undefined) continue;
      if (wasVolume === undefined || nowVolume === undefined) continue;
      expect({ seed, json: JSON.stringify(now.position) }).toEqual({
        seed,
        json: JSON.stringify(was.position),
      });
      if (nowVolume >= wasVolume - 1e-9) {
        expect({ seed, contained: contains(now.footprint, was.footprint) }).toEqual({
          seed,
          contained: true,
        });
      } else {
        decreasesSeen += 1;
        const restored = boundingBox([now.footprint, ownBoxOf(was, wasVolume)]);
        expect({ seed, contained: contains(restored, was.footprint) }).toEqual({
          seed,
          contained: true,
        });
      }
      checked += 1;
    }
    expect(checked).toBeGreaterThan(0);
    expect(decreasesSeen).toBeGreaterThan(0);
  });

  // The exception as a MEASURED counterexample rather than a branch in a loop.
  //
  // It is spelled out on one named seed with its numbers as literals, because a
  // conditional inside a 25-seed property family is exactly where a false claim
  // hides: every row above would still pass if the condition never held, and the
  // non-vacuity counters above only prove that it held SOMEWHERE. This row says
  // where, and what the numbers were, so a later edit that quietly renormalised
  // `rollUpVolume` to the parent's own estimate — making discovery look like
  // refinement, which `volume.ts` records that it refuses to do — fails here
  // with the exact figure that changed.
  it("discloses the measured case where a split lowers believed mass", () => {
    const seed = 8;
    const target = "g-11";
    const tree = generateTree(seed);
    expect(splitTargetOf(tree)).toBe(target);

    const children = splitChildrenOf(target, 1 + (seed % 4));
    expect(children).toHaveLength(1);
    const beforeLaid = lay(tree.pieces, tree.rootKey);
    const afterLaid = lay([...tree.pieces, ...children], tree.rootKey);
    const was = beforeLaid.grammar.byKey.get(target);
    const now = afterLaid.grammar.byKey.get(target);

    // The leaf is ESTIMATED, which is what makes the decrease possible at all:
    // an unestimated leaf carries volume 1 and a split can only add to it.
    expect(was?.ownEstimateVolume).toBe(1.5);
    expect(was?.volume).toBe(1.5);
    // One unestimated child sums to 1, and `rollUpVolume` does NOT renormalise
    // that back up to the parent's own 1.5 estimate.
    expect(now?.volume).toBe(1);
    expect(now?.ownEstimateVolume).toBe(1.5);

    const placementBefore = beforeLaid.byKey.get(target);
    const placementAfter = afterLaid.byKey.get(target);
    expect(placementBefore).toBeDefined();
    expect(placementAfter).toBeDefined();
    // The origin is byte-identical: the piece did not move, it lost mass.
    expect(JSON.stringify(placementAfter?.position)).toBe(
      JSON.stringify(placementBefore?.position),
    );
    // And the own box side fell exactly from sqrt(1.5) to 1.
    expect(ownBoxOf(placementBefore as PiecePlacement, 1.5).width).toBeCloseTo(
      Math.sqrt(1.5),
      12,
    );
    expect(ownBoxOf(placementAfter as PiecePlacement, 1).width).toBe(1);
  });
});

// The three non-vacuity rows AC-2 names. Each generates its own seeds, because
// the criterion gate reruns a named test alone.
describe("the generated trees reach the cases AC-2 names (AC-2 non-vacuity)", () => {
  it("produced at least one tree of depth 3 or more", () => {
    const depthsSeen: number[] = [];
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      depthsSeen.push(Math.max(...depthsOf(tree).values()));
    }
    expect(Math.max(...depthsSeen)).toBeGreaterThanOrEqual(3);
    // And varies, so one lucky deep tree is not carrying every seed.
    expect(new Set(depthsSeen).size).toBeGreaterThan(1);
  });

  it("directed at least one append into a parent that already had ten children", () => {
    const fanouts: number[] = [];
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = appendTargetOf(tree);
      if (target === null) continue;
      fanouts.push((childrenByParent(tree).get(target) ?? []).length);
    }
    expect(Math.max(...fanouts)).toBeGreaterThanOrEqual(10);
  });

  it("split at least one leaf sitting at depth 2 or deeper", () => {
    const depthsSplit: number[] = [];
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      depthsSplit.push(depthsOf(tree).get(target) ?? 0);
    }
    expect(Math.max(...depthsSplit)).toBeGreaterThanOrEqual(2);
  });

  // BREAK: every assertion above is vacuous if the generator produces one shape.
  it("generates trees of varying size and the same tree twice per seed", () => {
    const sizes = SEEDS.map((seed) => generateTree(seed).pieces.length);
    expect(new Set(sizes).size).toBeGreaterThan(5);
    expect(Math.max(...sizes)).toBeGreaterThan(50);
    expect(JSON.stringify(generateTree(987))).toBe(JSON.stringify(generateTree(987)));
    expect(JSON.stringify(generateTree(987))).not.toBe(JSON.stringify(generateTree(610)));
  });
});
