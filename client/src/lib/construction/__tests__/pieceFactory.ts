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
 * The shape of the live measurement (2026-12-09, read-only on the live
 * database), reproduced deterministically — jest cannot reach the database.
 *
 * 1 root + 14 direct assemblies + 277 leaves = 292 pieces at depth 2, with the
 * measured state mix carried VERBATIM: 212 backlog, 48 done, 16 wont_do, 11
 * blocked, 5 in_progress. Those five numbers sum to 292, not to the 291 the
 * measurement also names; AC-7 asks for "at least 291 pieces", so the state mix
 * is kept exact and the total is 292 rather than silently dropping a piece from
 * one of the five measured counts. See the test-design checkpoint for this run.
 *
 * EVERY piece is unestimated, as on live data where 0 of 3,887 tickets carry an
 * estimate, and 0 are conceptual. Leaf counts per assembly are deliberately
 * UNEVEN (1, 2, 3, ... 13, then 186) so the weight trap AC-8 is about is present
 * in the fixture rather than designed out of it: an even split would make a
 * 64x volume difference on identical evidence invisible while every focused test
 * still passed.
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
  leafCount: 277,
  pieceCount: 292,
  countedLeafCount: 261,
  states: Object.freeze({ backlog: 212, done: 48, wont_do: 16, blocked: 11, in_progress: 5 }),
  scaffoldCount: 5,
  validatedCount: 20,
  implementedCount: 28,
});

/** Flat 1-based leaf indices that carry each non-backlog state. */
const DONE_RANGE = [1, 48] as const;
const WONT_DO_RANGE = [49, 64] as const;
const BLOCKED_RANGE = [65, 75] as const;
const IN_PROGRESS_RANGE = [76, 80] as const;
/** The 5 `kind: "scaffold"` leaves, all inside the backlog range. */
const SCAFFOLD_LEAVES = new Set([100, 120, 140, 160, 180]);

function inRange(n: number, range: readonly [number, number]): boolean {
  return n >= range[0] && n <= range[1];
}

export function assemblyKeyFor(index: number): string {
  return `asm-${String(index).padStart(2, "0")}`;
}

/** Assembly i (1-based) holds this many leaves. */
export function leavesInAssembly(index: number): number {
  return index === 14 ? 186 : index;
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
