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

/** The four AC-2 assertions, run for one before/after pair. */
function assertNothingElseMoved(
  before: Laid,
  after: Laid,
  beforePieces: readonly ConstructionPiece[],
  afterPieces: readonly ConstructionPiece[],
  changedKeys: readonly string[],
  seed: number,
): void {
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

  // (b) each proper ancestor's new footprint CONTAINS its previous footprint and
  // never shrinks. Asserted POSITIVELY: an exception that is only excluded from
  // the check above is the hole the whole criterion leaks through.
  for (const ancestorKey of ancestors) {
    const was = before.byKey.get(ancestorKey);
    const now = after.byKey.get(ancestorKey);
    if (was === undefined || now === undefined) continue;
    expect({ seed, ancestorKey, contained: contains(now.footprint, was.footprint) }).toEqual({
      seed,
      ancestorKey,
      contained: true,
    });
    expect(now.footprint.width).toBeGreaterThanOrEqual(was.footprint.width - 1e-9);
    expect(now.footprint.height).toBeGreaterThanOrEqual(was.footprint.height - 1e-9);
  }

  // (d) the relative back-to-front order of any two PRE-EXISTING pieces is
  // unchanged, so -2896's DOM control order is stable under append.
  const preExisting = new Set(beforePieces.map((p) => p.pieceKey));
  const beforeOrder = before.order.filter((key) => preExisting.has(key));
  const afterOrder = after.order.filter((key) => preExisting.has(key));
  expect(afterOrder).toEqual(beforeOrder);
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
      assertNothingElseMoved(
        lay(tree.pieces, tree.rootKey),
        lay(after, tree.rootKey),
        tree.pieces,
        after,
        [appended.pieceKey],
        seed,
      );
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
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      const children = splitChildrenOf(target, 1 + (seed % 4));
      const after = [...tree.pieces, ...children];
      assertNothingElseMoved(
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
  it("never shrinks the split leaf's own footprint", () => {
    let checked = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      const target = splitTargetOf(tree);
      if (target === null) continue;
      const children = splitChildrenOf(target, 1 + (seed % 4));
      const was = lay(tree.pieces, tree.rootKey).byKey.get(target);
      const now = lay([...tree.pieces, ...children], tree.rootKey).byKey.get(target);
      if (was === undefined || now === undefined) continue;
      expect(contains(now.footprint, was.footprint)).toBe(true);
      checked += 1;
    }
    expect(checked).toBeGreaterThan(0);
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
