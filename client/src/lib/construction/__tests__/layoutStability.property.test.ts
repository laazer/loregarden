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
//   1. ONE LITERAL `it` NAME per family. A name built at runtime by the
//      parameterising `each` helper defeats the criterion gate, which finds a
//      test by scanning for its literal name and reported four such names
//      `not found` on this very directory. AC-1c states the rule as a grep:
//      that helper's spelling must not appear in a changed test file at all,
//      comments included, so it is described here and never written. The
//      seed loop lives inside the body and every failure names its seed.
//   2. Each premise is computed INSIDE its own test body with no module-level
//      state. The gate reruns a named test alone, so a premise a sibling test
//      set is no premise at all.
//
// AC-1c (lg-construction-view-2895) — every `it` below, the non-vacuity family
// included, runs under ALL THREE archetypes, with the archetype loop INSIDE the
// literal `it` body beside the seed loop and every failure naming its archetype
// as well as its seed. The loop is inside the body for rule 1 above: an
// parameterising helper over the archetypes would build three names at runtime
// and the criterion gate has already reported exactly that on this directory. A
// parameterised `describe` would do the same thing one level up.
//
// What the archetype loop does NOT assert is that the archetype changes
// anything: every row here is an equality between two runs of the SAME
// archetype, so an implementation that ignored the option would pass the whole
// file three times over. That hole is closed by the last family in this file
// and by `archetype.test.ts`'s own "draws tower and bridge differently" row.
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

/** The three archetypes Phase 2 ships (AC-1c). `village` is also the default. */
const ARCHETYPES = ["village", "tower", "bridge"] as const;

type Archetype = (typeof ARCHETYPES)[number];

function optionsFor(archetype: Archetype) {
  return { ...NO_SUPPORT, archetype };
}

/**
 * Every archetype exercised the SAME non-zero number of trees.
 *
 * Not a product of `ARCHETYPES.length * SEEDS.length`: a seed whose generated
 * tree has no append or split target is skipped, exactly as this file already
 * skipped it before the archetype loop existed, and how many seeds that is is
 * the generator's business rather than a number to pin here. What matters is
 * that the three archetypes each ran the same trees — a loop that silently did
 * less work for one archetype is the way a parameterised family goes vacuous
 * for two thirds of its cases and still reports green.
 */
function expectEveryArchetypeRanTheSameTrees(runs: Map<Archetype, number>): void {
  const counts = ARCHETYPES.map((archetype) => runs.get(archetype) ?? 0);
  expect(counts[0]).toBeGreaterThan(0);
  for (const archetype of ARCHETYPES) {
    expect({ archetype, runs: runs.get(archetype) ?? 0 }).toEqual({
      archetype,
      runs: counts[0],
    });
  }
}

interface Laid {
  grammar: ConstructionGrammarResult;
  byKey: Map<string, PiecePlacement>;
  order: string[];
}

function lay(
  pieces: readonly ConstructionPiece[],
  rootKey: string,
  archetype: Archetype,
): Laid {
  const grammar = buildConstructionGrammar({ pieces: [...pieces], rootKey });
  const layout = layoutConstruction(grammar, optionsFor(archetype));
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
  archetype: Archetype,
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
    expect({ seed, archetype, key, emitted: now !== undefined }).toEqual({
      seed,
      archetype,
      key,
      emitted: true,
    });
    expect({ seed, archetype, key, json: JSON.stringify(now?.position) }).toEqual({
      seed,
      archetype,
      key,
      json: JSON.stringify(placement.position),
    });
    expect({ seed, archetype, key, json: JSON.stringify(now?.footprint) }).toEqual({
      seed,
      archetype,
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
    expect({ seed, archetype, key, json: JSON.stringify(now.position) }).toEqual({
      seed,
      archetype,
      key,
      json: JSON.stringify(was.position),
    });
    // And the own box is exactly the square of side `sqrt(volume)` at that
    // origin, strictly smaller than it was: the shrink is the data's, not a
    // rounding artefact the layout introduced.
    const nowVolume = after.grammar.byKey.get(key)?.volume ?? 0;
    const wasVolume = before.grammar.byKey.get(key)?.volume ?? 0;
    expect({ seed, archetype, key, side: ownBoxOf(now, nowVolume).width }).toEqual({
      seed,
      archetype,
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
    expect({ seed, archetype, ancestorKey, json: JSON.stringify(now.position) }).toEqual({
      seed,
      archetype,
      ancestorKey,
      json: JSON.stringify(was.position),
    });

    const subtree = subtreeKeysOf(afterPieces, ancestorKey);
    const withdrawn = [...decreasedKeys].filter((key) => subtree.has(key));
    if (withdrawn.length === 0) {
      expect({
        seed,
        archetype,
        ancestorKey,
        contained: contains(now.footprint, was.footprint),
      }).toEqual({ seed, archetype, ancestorKey, contained: true });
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
    expect({ seed, archetype, ancestorKey, contained: contains(restored, was.footprint) }).toEqual({
      seed,
      archetype,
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
    const runs = new Map<Archetype, number>();
    // AC-1c — the archetype loop sits beside the seed loop, in this body.
    for (const archetype of ARCHETYPES) {
      let runsExercised = 0;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = appendTargetOf(tree);
        if (target === null) continue;
        const appended = appendedLeafUnder(target);
        const after = [...tree.pieces, appended];
        const decreased = assertNothingElseMoved(
          lay(tree.pieces, tree.rootKey, archetype),
          lay(after, tree.rootKey, archetype),
          tree.pieces,
          after,
          [appended.pieceKey],
          seed,
          archetype,
        );
        // An APPEND can only add mass: the appended leaf is unestimated and
        // carries volume 1, which every ancestor's counted sum takes on. So the
        // volume-decrease branch of (b) must never fire here, and the footprint
        // claim is unconditional for this half of AC-2. The conditional half
        // belongs to the split alone, which is where it is exercised.
        expect({ seed, archetype, decreased }).toEqual({ seed, archetype, decreased: 0 });
        runsExercised += 1;
      }
      runs.set(archetype, runsExercised);
    }
    expectEveryArchetypeRanTheSameTrees(runs);
  });

  // BREAK: appending at the END of the array is the easy case for any
  // order-dependent fold. Appending at the FRONT, and in the middle, is the one
  // that catches it — and it must give the same answer as appending at the end.
  it("gives the same layout wherever the new leaf sits in the input array", () => {
    const runs = new Map<Archetype, number>();
    for (const archetype of ARCHETYPES) {
      let runsExercised = 0;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = appendTargetOf(tree);
        if (target === null) continue;
        const appended = appendedLeafUnder(target);
        const options = optionsFor(archetype);
        const atEnd = JSON.stringify(
          layoutConstruction(
            buildConstructionGrammar({ pieces: [...tree.pieces, appended], rootKey: tree.rootKey }),
            options,
          ),
        );
        const atFront = JSON.stringify(
          layoutConstruction(
            buildConstructionGrammar({ pieces: [appended, ...tree.pieces], rootKey: tree.rootKey }),
            options,
          ),
        );
        const middle = Math.floor(tree.pieces.length / 2);
        const inMiddle = JSON.stringify(
          layoutConstruction(
            buildConstructionGrammar({
              pieces: [...tree.pieces.slice(0, middle), appended, ...tree.pieces.slice(middle)],
              rootKey: tree.rootKey,
            }),
            options,
          ),
        );
        expect({ seed, archetype, same: atFront === atEnd }).toEqual({
          seed,
          archetype,
          same: true,
        });
        expect({ seed, archetype, same: inMiddle === atEnd }).toEqual({
          seed,
          archetype,
          same: true,
        });
        runsExercised += 1;
      }
      runs.set(archetype, runsExercised);
    }
    expectEveryArchetypeRanTheSameTrees(runs);
  });
});

describe("splitting a leaf in place (AC-2)", () => {
  it("moves nothing but the split leaf and its proper ancestors, over 25 seeds", () => {
    const runs = new Map<Archetype, number>();
    const decreasesPerArchetype = new Map<Archetype, number>();
    for (const archetype of ARCHETYPES) {
      let forThisArchetype = 0;
      let runsExercised = 0;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = splitTargetOf(tree);
        if (target === null) continue;
        const children = splitChildrenOf(target, 1 + (seed % 4));
        const after = [...tree.pieces, ...children];
        forThisArchetype += assertNothingElseMoved(
          lay(tree.pieces, tree.rootKey, archetype),
          lay(after, tree.rootKey, archetype),
          tree.pieces,
          after,
          [target, ...children.map((c) => c.pieceKey)],
          seed,
          archetype,
        );
        runsExercised += 1;
      }
      decreasesPerArchetype.set(archetype, forThisArchetype);
      runs.set(archetype, runsExercised);
    }
    expectEveryArchetypeRanTheSameTrees(runs);
    // Non-vacuity for the ONE conditional in all of AC-2: at least one seed
    // really did reach the volume-decrease branch. A condition no input
    // satisfies is not an exception, it is a hole, and it would pass this
    // family whether the branch asserted anything or nothing at all.
    //
    // BREAK: asserted PER ARCHETYPE rather than once over the three. A single
    // counter is satisfied by one archetype reaching the branch, so the
    // exception could be a hole under the other two and no row would say so.
    for (const archetype of ARCHETYPES) {
      expect({ archetype, reached: (decreasesPerArchetype.get(archetype) ?? 0) > 0 }).toEqual({
        archetype,
        reached: true,
      });
    }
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
    const runs = new Map<Archetype, number>();
    for (const archetype of ARCHETYPES) {
      let parentsChecked = 0;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = splitTargetOf(tree);
        if (target === null) continue;
        const children = splitChildrenOf(target, 1 + (seed % 4));
        const after = lay([...tree.pieces, ...children], tree.rootKey, archetype);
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
        expect({ seed, archetype, x: parent.footprint.x }).toEqual({
          seed,
          archetype,
          x: expected.x,
        });
        expect({ seed, archetype, y: parent.footprint.y }).toEqual({
          seed,
          archetype,
          y: expected.y,
        });
        expect(parent.footprint.width).toBeCloseTo(expected.width, 9);
        expect(parent.footprint.height).toBeCloseTo(expected.height, 9);
        parentsChecked += 1;
      }
      runs.set(archetype, parentsChecked);
    }
    expectEveryArchetypeRanTheSameTrees(runs);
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
    const runs = new Map<Archetype, number>();
    const decreasesPerArchetype = new Map<Archetype, number>();
    for (const archetype of ARCHETYPES) {
      let decreasesSeen = 0;
      let checked = 0;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = splitTargetOf(tree);
        if (target === null) continue;
        const children = splitChildrenOf(target, 1 + (seed % 4));
        const beforeLaid = lay(tree.pieces, tree.rootKey, archetype);
        const afterLaid = lay([...tree.pieces, ...children], tree.rootKey, archetype);
        const was = beforeLaid.byKey.get(target);
        const now = afterLaid.byKey.get(target);
        const wasVolume = beforeLaid.grammar.byKey.get(target)?.volume;
        const nowVolume = afterLaid.grammar.byKey.get(target)?.volume;
        if (was === undefined || now === undefined) continue;
        if (wasVolume === undefined || nowVolume === undefined) continue;
        expect({ seed, archetype, json: JSON.stringify(now.position) }).toEqual({
          seed,
          archetype,
          json: JSON.stringify(was.position),
        });
        if (nowVolume >= wasVolume - 1e-9) {
          expect({ seed, archetype, contained: contains(now.footprint, was.footprint) }).toEqual({
            seed,
            archetype,
            contained: true,
          });
        } else {
          decreasesSeen += 1;
          const restored = boundingBox([now.footprint, ownBoxOf(was, wasVolume)]);
          expect({ seed, archetype, contained: contains(restored, was.footprint) }).toEqual({
            seed,
            archetype,
            contained: true,
          });
        }
        checked += 1;
      }
      decreasesPerArchetype.set(archetype, decreasesSeen);
      runs.set(archetype, checked);
    }
    expectEveryArchetypeRanTheSameTrees(runs);
    for (const archetype of ARCHETYPES) {
      expect({ archetype, reached: (decreasesPerArchetype.get(archetype) ?? 0) > 0 }).toEqual({
        archetype,
        reached: true,
      });
    }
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
    // The archetype loop is real here rather than ceremony: the VOLUME figures
    // are the grammar's and cannot move with the archetype, so running all
    // three is how this row says so — a layout that leaked geometry back into
    // `volume` would show up as one archetype disagreeing with the literals.
    for (const archetype of ARCHETYPES) {
      const beforeLaid = lay(tree.pieces, tree.rootKey, archetype);
      const afterLaid = lay([...tree.pieces, ...children], tree.rootKey, archetype);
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
    }
  });
});

// The three non-vacuity rows AC-2 names. Each generates its own seeds, because
// the criterion gate reruns a named test alone.
describe("the generated trees reach the cases AC-2 names (AC-2 non-vacuity)", () => {
  it("produced at least one tree of depth 3 or more", () => {
    for (const archetype of ARCHETYPES) {
      const depthsSeen: number[] = [];
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        depthsSeen.push(Math.max(...depthsOf(tree).values()));
        // AC-1c — the archetype loop is made to do work rather than spin: the
        // deep tree is actually LAID under this archetype and every generated
        // piece comes back placed. A branch that dropped a frame below some
        // depth would pass every equality in this file, because an absent
        // piece is absent from both the before and the after run.
        //
        // A ONE-PIECE tree is excluded, and that is `layout.ts`'s own rule
        // rather than an exemption: a root with no children is UX-4's EMPTY
        // state, which emits no placement at all, so it has nothing to say
        // about an archetype's frames.
        if (tree.pieces.length <= 1) continue;
        const laid = lay(tree.pieces, tree.rootKey, archetype);
        expect({ seed, archetype, placed: laid.order.length }).toEqual({
          seed,
          archetype,
          placed: tree.pieces.length,
        });
      }
      expect({ archetype, deepest: Math.max(...depthsSeen) >= 3 }).toEqual({
        archetype,
        deepest: true,
      });
      // And varies, so one lucky deep tree is not carrying every seed.
      expect(new Set(depthsSeen).size).toBeGreaterThan(1);
    }
  });

  it("directed at least one append into a parent that already had ten children", () => {
    for (const archetype of ARCHETYPES) {
      const fanouts: number[] = [];
      let widest: { seed: number; target: string; count: number } | null = null;
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = appendTargetOf(tree);
        if (target === null) continue;
        const count = (childrenByParent(tree).get(target) ?? []).length;
        fanouts.push(count);
        if (widest === null || count > widest.count) widest = { seed, target, count };
      }
      expect({ archetype, wide: Math.max(...fanouts) >= 10 }).toEqual({ archetype, wide: true });
      // The ten-child parent is laid under this archetype and its children are
      // all distinct placements. Tower puts every child of one frame on the
      // same bottom edge, so this is the row where a branch that collapsed the
      // horizontal offset — the cheapest way to read "a vertical step" — would
      // stack ten pieces on one point and be caught.
      if (widest === null) throw new Error("no append target in any generated tree");
      const widestTree = generateTree(widest.seed);
      const laid = lay(widestTree.pieces, widestTree.rootKey, archetype);
      const childKeys = childrenByParent(widestTree).get(widest.target) ?? [];
      const origins = new Set(
        childKeys.map((key) => JSON.stringify(laid.byKey.get(key)?.position)),
      );
      expect({ archetype, distinct: origins.size }).toEqual({
        archetype,
        distinct: childKeys.length,
      });
    }
  });

  it("split at least one leaf sitting at depth 2 or deeper", () => {
    for (const archetype of ARCHETYPES) {
      const depthsSplit: number[] = [];
      for (const seed of SEEDS) {
        const tree = generateTree(seed);
        const target = splitTargetOf(tree);
        if (target === null) continue;
        depthsSplit.push(depthsOf(tree).get(target) ?? 0);
        // Laid under this archetype, so the deep split target really has a
        // placement to compare before and after.
        const laid = lay(tree.pieces, tree.rootKey, archetype);
        expect({ seed, archetype, placed: laid.byKey.has(target) }).toEqual({
          seed,
          archetype,
          placed: true,
        });
      }
      expect({ archetype, deep: Math.max(...depthsSplit) >= 2 }).toEqual({
        archetype,
        deep: true,
      });
    }
  });

  // BREAK: every assertion above is vacuous if the generator produces one shape.
  it("generates trees of varying size and the same tree twice per seed", () => {
    const sizes = SEEDS.map((seed) => generateTree(seed).pieces.length);
    expect(new Set(sizes).size).toBeGreaterThan(5);
    expect(Math.max(...sizes)).toBeGreaterThan(50);
    expect(JSON.stringify(generateTree(987))).toBe(JSON.stringify(generateTree(987)));
    expect(JSON.stringify(generateTree(987))).not.toBe(JSON.stringify(generateTree(610)));
    // And the layout is stable per archetype across two runs of one tree: the
    // generator's determinism is only half of what every equality above needs.
    for (const archetype of ARCHETYPES) {
      const tree = generateTree(987);
      const once = lay(tree.pieces, tree.rootKey, archetype);
      const twice = lay(tree.pieces, tree.rootKey, archetype);
      const first = JSON.stringify(once.byKey.get(tree.rootKey));
      const second = JSON.stringify(twice.byKey.get(tree.rootKey));
      expect({ archetype, first }).toEqual({ archetype, first: second });
    }
  });

  // BREAK: every row in this file is an equality between two runs of the SAME
  // archetype, so an implementation that accepted `archetype` and ignored it
  // would pass the entire file three times over. This row is the one that
  // refuses that: on a generated tree with real nesting the three archetypes
  // must draw three different structures, and each must differ from the other
  // two in the POSITIONS it emits and not merely somewhere in the JSON.
  it("draws a different structure under each of the three archetypes", () => {
    let treesChecked = 0;
    for (const seed of SEEDS) {
      const tree = generateTree(seed);
      if (Math.max(...depthsOf(tree).values()) < 2) continue;
      const positions = ARCHETYPES.map((archetype) => {
        const laid = lay(tree.pieces, tree.rootKey, archetype);
        return JSON.stringify(laid.order.map((key) => laid.byKey.get(key)?.position));
      });
      expect({ seed, distinct: new Set(positions).size }).toEqual({ seed, distinct: 3 });
      treesChecked += 1;
    }
    expect(treesChecked).toBeGreaterThan(0);
  });
});
