// Shared, deterministic test input. Not a jest test file (jest's testMatch only
// collects *.test.ts), and not a module of the grammar: it exports no behaviour,
// only fixtures, so purity.test.ts's source-file set excludes __tests__ entirely.
import type { ConstructionPiece, ConstructionStage } from "../pieceInput";

/**
 * A fully-specified, unremarkable piece. Every field is named explicitly so a
 * test that cares about one field overrides exactly that one, and a default
 * cannot quietly carry a test.
 */
export function piece(overrides: Partial<ConstructionPiece> = {}): ConstructionPiece {
  return {
    pieceKey: "p",
    ticketExternalId: "lg-test-1",
    label: "A piece",
    parentKey: null,
    state: "backlog",
    stages: [],
    delivery: null,
    isConceptual: false,
    kind: "build",
    estimateLowCycles: null,
    estimateHighCycles: null,
    blockingIssues: "",
    startHold: null,
    ...overrides,
  };
}

export const ALL_PENDING: ConstructionStage[] = [
  { key: "plan", status: "pending" },
  { key: "implement", status: "pending" },
];

export const IMPLEMENT_DONE: ConstructionStage[] = [
  { key: "plan", status: "done" },
  { key: "implement", status: "done" },
];

export const IMPLEMENT_RUNNING: ConstructionStage[] = [
  { key: "plan", status: "done" },
  { key: "implement", status: "running" },
];

/**
 * The leaf count of each of the 14 direct assemblies, by ascending index.
 *
 * MEASURED, read-only on the live database 2026-12-09, on the largest live
 * initiative (init-tinkercg-build-1). The previous shape here was 1, 2, 3, …
 * 13, then 186, which matches NO live initiative: it overstated the largest
 * assembly at 64% of all leaves where the measurement says 23%, and made the
 * smallest a single leaf where the measurement's smallest is six.
 *
 * It is corrected rather than added beside, per lg-construction-view-2894's
 * UX-3 and the `internal` compatibility posture: a second fixture beside a
 * wrong one leaves a scenario that disagrees with production in the tree, which
 * CLAUDE.md records as worse than no scenario at all.
 */
const LEAVES_PER_ASSEMBLY = Object.freeze([
  6, 6, 6, 7, 7, 9, 10, 12, 17, 19, 23, 27, 64, 65,
] as const);

/**
 * The shape of the live measurement (2026-12-09, read-only on the live
 * database), reproduced deterministically — jest cannot reach the database.
 *
 * 1 root + 14 direct assemblies + 278 leaves = 293 rows in `pieces`, over the
 * 292 live SUBTREE pieces the measurement names (`subtreePieceCount`, root
 * excluded). Both numbers are carried separately on purpose: conflating them is
 * what produced this fixture's old recorded wart, where the five measured state
 * counts summed to 292 and the measurement also named 291.
 *
 * The state mix is carried VERBATIM over the 292 non-root pieces: 212 backlog,
 * 48 done, 16 wont_do, 11 blocked, 5 in_progress. All 14 assemblies are
 * backlog, so 198 of the 278 leaves are too.
 *
 * The 16 wont_do leaves sit INSIDE assembly 13 (64 leaves) rather than in a
 * block low in the flat index. Under the corrected distribution the eight
 * smallest assemblies hold 6…12 leaves, so any contiguous 16-leaf abandoned
 * block wholly abandons at least one assembly; `rollUpVolume` then gives that
 * assembly its own mass of 1 as a childless piece, and the root identity
 * `root.volume === countedLeafCount === leafCount − wont_do` breaks by exactly
 * the number of wholly abandoned assemblies. The old fixture avoided this by
 * luck, not by design.
 *
 * EVERY piece is unestimated, as on live data where 0 of 3,887 tickets carry an
 * estimate, and 0 are conceptual.
 */
export const LIVE_SHAPE = Object.freeze({
  rootKey: "root-0",
  /**
   * The root's own parent, which is NOT in the handed set. A real subtree root
   * is reached by drilling into it, so its `parentKey` names the piece above it:
   * measured read-only on the live database 2026-12-09, 33 of 129 milestones
   * carry a parent, and all 14 direct assemblies of init-tinkercg-build-1 are
   * milestones with one. Giving the fixture root `parentKey: null` was the one
   * shape that needs no `rootKey` at all, and it hid a defect that floated the
   * root of every real subtree.
   */
  rootParentKey: "milestone-outside-set",
  assemblyCount: 14,
  leafCount: 278,
  /** The measured live SUBTREE piece count: 14 assemblies + 278 leaves. */
  subtreePieceCount: 292,
  /** Rows in this fixture's `pieces` array: the root plus the subtree. */
  pieceCount: 293,
  countedLeafCount: 262,
  states: Object.freeze({ backlog: 212, done: 48, wont_do: 16, blocked: 11, in_progress: 5 }),
  scaffoldCount: 5,
  validatedCount: 20,
  implementedCount: 28,
  /** 11 distinct values across the 14 assemblies: 6, 7, 9, 10, 12, 17, 19, 23, 27, 64, 65. */
  distinctLeafCounts: 11,
  minLeafCount: 6,
  maxLeafCount: 65,
  /** The largest assembly holds 23% of leaves, not the old shape's 64%. */
  largestAssemblyLeafShare: 65 / 278,
});

/** Flat 1-based leaf indices that carry each non-backlog state. */
const DONE_RANGE = [1, 48] as const;
/** Inside assembly 13 (flat 150-213), so no assembly is wholly abandoned. */
const WONT_DO_RANGE = [150, 165] as const;
const BLOCKED_RANGE = [166, 176] as const;
const IN_PROGRESS_RANGE = [177, 181] as const;
/** The 5 `kind: "scaffold"` leaves, all on backlog leaves. */
const SCAFFOLD_LEAVES = new Set([60, 80, 100, 200, 250]);

function inRange(n: number, range: readonly [number, number]): boolean {
  return n >= range[0] && n <= range[1];
}

export function assemblyKeyFor(index: number): string {
  return `asm-${String(index).padStart(2, "0")}`;
}

/** Assembly i (1-based) holds this many leaves. */
export function leavesInAssembly(index: number): number {
  return LEAVES_PER_ASSEMBLY[index - 1];
}

function leafFor(flatIndex: number, assemblyIndex: number, withinIndex: number): ConstructionPiece {
  const base = piece({
    pieceKey: `leaf-${assemblyIndex}-${withinIndex}`,
    ticketExternalId: `lg-live-${flatIndex}`,
    label: `Leaf ${flatIndex}`,
    parentKey: assemblyKeyFor(assemblyIndex),
    stages: ALL_PENDING,
    kind: SCAFFOLD_LEAVES.has(flatIndex) ? "scaffold" : "build",
  });
  if (inRange(flatIndex, DONE_RANGE)) {
    return {
      ...base,
      state: "done",
      stages: IMPLEMENT_DONE,
      delivery: flatIndex <= 20 ? "on_base" : "landed_not_on_base",
    };
  }
  if (inRange(flatIndex, WONT_DO_RANGE)) return { ...base, state: "wont_do" };
  if (inRange(flatIndex, BLOCKED_RANGE)) {
    return { ...base, state: "blocked", blockingIssues: `Waiting on upstream ${flatIndex}.` };
  }
  if (inRange(flatIndex, IN_PROGRESS_RANGE)) {
    return { ...base, state: "in_progress", stages: IMPLEMENT_RUNNING };
  }
  return base;
}

export function buildLiveShapeTree(): { pieces: ConstructionPiece[]; rootKey: string } {
  const pieces: ConstructionPiece[] = [
    piece({
      pieceKey: LIVE_SHAPE.rootKey,
      ticketExternalId: "init-tinkercg-build-1",
      label: "Initiative root",
      parentKey: LIVE_SHAPE.rootParentKey,
      stages: ALL_PENDING,
    }),
  ];
  for (let i = 1; i <= LIVE_SHAPE.assemblyCount; i += 1) {
    pieces.push(
      piece({
        pieceKey: assemblyKeyFor(i),
        ticketExternalId: `lg-assembly-${i}`,
        label: `Assembly ${i}`,
        parentKey: LIVE_SHAPE.rootKey,
        stages: ALL_PENDING,
      }),
    );
  }
  let flat = 0;
  for (let i = 1; i <= LIVE_SHAPE.assemblyCount; i += 1) {
    for (let j = 1; j <= leavesInAssembly(i); j += 1) {
      flat += 1;
      pieces.push(leafFor(flat, i, j));
    }
  }
  return { pieces, rootKey: LIVE_SHAPE.rootKey };
}

/**
 * The live shape repeated `factor` times under one root: `1 + 292 * factor`
 * pieces, with the same per-assembly leaf distribution in every copy.
 *
 * AC-5's linearity oracle needs a tree of 4x the live piece count whose SHAPE
 * is the live shape, not a flat fan or a deep chain — either of those would
 * change which term of a quadratic implementation dominates and let the oracle
 * pass a layout that is quadratic on real data.
 */
export function buildScaledLiveShapeTree(factor: number): {
  pieces: ConstructionPiece[];
  rootKey: string;
} {
  const rootKey = "scaled-root";
  const pieces: ConstructionPiece[] = [
    piece({
      pieceKey: rootKey,
      ticketExternalId: "init-scaled-1",
      label: "Scaled root",
      parentKey: "milestone-outside-set",
      stages: ALL_PENDING,
    }),
  ];
  for (let copy = 0; copy < factor; copy += 1) {
    for (let i = 1; i <= LIVE_SHAPE.assemblyCount; i += 1) {
      const assemblyKey = `scaled-asm-${copy}-${i}`;
      pieces.push(
        piece({
          pieceKey: assemblyKey,
          ticketExternalId: `lg-scaled-assembly-${copy}-${i}`,
          label: `Scaled assembly ${copy}.${i}`,
          parentKey: rootKey,
          stages: ALL_PENDING,
        }),
      );
      for (let j = 1; j <= leavesInAssembly(i); j += 1) {
        pieces.push(
          piece({
            pieceKey: `scaled-leaf-${copy}-${i}-${j}`,
            ticketExternalId: `lg-scaled-${copy}-${i}-${j}`,
            label: `Scaled leaf ${copy}.${i}.${j}`,
            parentKey: assemblyKey,
            stages: ALL_PENDING,
          }),
        );
      }
    }
  }
  return { pieces, rootKey };
}

/**
 * A root with `depth` levels of nesting below it, branching `branching` ways at
 * every level. UX-6's proof that the nesting rule has no depth constant: depth 6
 * is live data's depth 3 run through the same code path three more times.
 */
export function buildDeepTree(
  depth: number,
  branching = 2,
): { pieces: ConstructionPiece[]; rootKey: string; maxDepth: number } {
  const rootKey = "deep-root";
  const pieces: ConstructionPiece[] = [
    piece({
      pieceKey: rootKey,
      ticketExternalId: "init-deep-1",
      label: "Deep root",
      parentKey: "milestone-outside-set",
      stages: ALL_PENDING,
    }),
  ];
  let frontier = [rootKey];
  for (let level = 1; level <= depth; level += 1) {
    const next: string[] = [];
    for (const parentKey of frontier) {
      for (let i = 1; i <= branching; i += 1) {
        const key = `${parentKey}.${i}`;
        pieces.push(
          piece({
            pieceKey: key,
            ticketExternalId: `lg-deep-${key}`,
            label: `Deep ${key}`,
            parentKey,
            stages: ALL_PENDING,
          }),
        );
        next.push(key);
      }
    }
    frontier = next;
  }
  return { pieces, rootKey, maxDepth: depth };
}
