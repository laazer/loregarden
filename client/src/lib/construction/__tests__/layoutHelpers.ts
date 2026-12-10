// Shared, behaviour-free helpers for the layout suites. Not a jest test file
// (testMatch collects only *.test.ts) and not a module of the grammar, so
// purity.test.ts's source-file set does not reach it.
//
// THE MODULE SURFACE THESE SUITES PIN, for lg-construction-view-2894's
// implement stage. Everything below is imported from `../index`, which re-
// exports `./layout` and `./supporting`; `index.ts` is also what makes the two
// new modules reachable from the `kept-for:` marker the ts-unreachable gate
// reads.
//
//   layout.ts
//     type Box = { x: number; y: number; width: number; height: number }
//     interface PiecePlacement {
//       pieceKey: string
//       position: { x: number; y: number }   // the ORIGIN of the piece's own box
//       footprint: Box
//       supportLayer: number
//       collapsed: boolean
//     }
//     interface ConstructionLayoutOptions {
//       supporting?: readonly SupportingEdge[]    // default []
//       collapsedKeys?: readonly string[]         // default []
//     }
//     interface ConstructionLayoutResult {
//       pieces: PiecePlacement[]                  // depth asc, then pieceKey asc
//       byKey: ReadonlyMap<string, PiecePlacement>
//       rootBounds: Box
//       bounds: Box
//       hiddenKeys: string[]
//       floatingKeys: string[]
//       overlaps: { count: number; pairs: readonly [string, string][] }
//     }
//     const PLACEMENT_PROPERTY_KEYS, LAYOUT_RESULT_KEYS   // frozen, in order
//     function layoutConstruction(grammar, options?): ConstructionLayoutResult
//
//   supporting.ts
//     type ConstructionEdgeKind = "depends_on" | "dependents" | "related"
//     interface ConstructionEdge { fromKey: string; toKey: string; kind: ... }
//     interface SupportingEdge { prerequisiteKey; dependentKey; assemblyKey }
//     type SupportingRejectionReason   // SUPPORTING_REJECTION_REASONS, in order
//     interface SupportingRejection { edge: ConstructionEdge; reason: ... }
//     interface SupportingSelection { edges: SupportingEdge[]; rejected: SupportingRejection[] }
//     function selectSupporting(edges, grammar): SupportingSelection
//
// `position` is the own box's ORIGIN, so the own box is recoverable from the
// emitted `position` plus the grammar's `volume` — which is what lets AC-2(c)
// and AC-3 assert the footprint fold EXACTLY instead of only asserting
// containment, with no extra emitted field that UX-1 would have to justify.
import type { Box, ConstructionLayoutResult, PiecePlacement } from "../index";
import type { ConstructionPiece } from "../pieceInput";
import { piece } from "./pieceFactory";

/** Equality that is byte-identical in the sense AC-1 and AC-2 mean it. */
export function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** The piece's own square: origin at `position`, side `sqrt(volume)`. */
export function ownBoxOf(placement: PiecePlacement, volume: number): Box {
  const side = Math.sqrt(volume);
  return { x: placement.position.x, y: placement.position.y, width: side, height: side };
}

export function boundingBox(boxes: readonly Box[]): Box {
  const minX = Math.min(...boxes.map((b) => b.x));
  const minY = Math.min(...boxes.map((b) => b.y));
  const maxX = Math.max(...boxes.map((b) => b.x + b.width));
  const maxY = Math.max(...boxes.map((b) => b.y + b.height));
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

/** `inner` lies inside `outer`, to within `epsilon` on each edge. */
export function contains(outer: Box, inner: Box, epsilon = 1e-9): boolean {
  return (
    inner.x >= outer.x - epsilon &&
    inner.y >= outer.y - epsilon &&
    inner.x + inner.width <= outer.x + outer.width + epsilon &&
    inner.y + inner.height <= outer.y + outer.height + epsilon
  );
}

/** Strictly positive-area intersection: two boxes that only touch do not overlap. */
export function overlapsStrictly(a: Box, b: Box): boolean {
  const width = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
  const height = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
  return width > 0 && height > 0;
}

export function boxesDisjoint(a: Box, b: Box): boolean {
  return !overlapsStrictly(a, b);
}

/** Every number a box or a placement carries, for the no-NaN rows. */
export function numbersOf(result: ConstructionLayoutResult): number[] {
  const fromBox = (box: Box): number[] => [box.x, box.y, box.width, box.height];
  return [
    ...fromBox(result.rootBounds),
    ...fromBox(result.bounds),
    result.overlaps.count,
    ...result.pieces.flatMap((p) => [
      p.position.x,
      p.position.y,
      ...fromBox(p.footprint),
      p.supportLayer,
    ]),
  ];
}

/** The 32-bit LCG this directory already uses, so the seeds mean one thing. */
export function lcg(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 0x100000000;
  };
}

/** Fisher-Yates driven by `lcg`, so a shuffle is reproducible by its seed. */
export function shuffled<T>(items: readonly T[], seed: number): T[] {
  const rand = lcg(seed);
  const out = [...items];
  for (let i = out.length - 1; i > 0; i -= 1) {
    const j = Math.floor(rand() * (i + 1));
    const swap = out[i];
    out[i] = out[j];
    out[j] = swap;
  }
  return out;
}

export interface GeneratedTree {
  pieces: ConstructionPiece[];
  rootKey: string;
  /** Deepest level below the root, measured as the generator built it. */
  maxDepth: number;
}

/**
 * A seeded tree: depth 1-5 below the root, with the FIRST level branching up to
 * 13 ways so an append into an assembly that already holds >= 10 children is
 * reachable at all — AC-2's non-vacuity rows ask for that case by name, and a
 * uniform small branching factor never produces it.
 *
 * Pure in its seed and holding no state between calls, for the reason
 * `volumeConservation.property.test.ts` records: the criterion gate reruns a
 * named test ALONE, so a premise a sibling test established is no premise.
 */
export function generateTree(seed: number): GeneratedTree {
  const rand = lcg(seed);
  const intBelow = (n: number) => Math.floor(rand() * n);
  const maxDepth = 1 + intBelow(5);
  const pieces: ConstructionPiece[] = [];
  let counter = 0;

  const addNode = (parentKey: string | null, depth: number): string => {
    counter += 1;
    const key = `g-${counter}`;
    const estimated = rand() < 0.4;
    const low = intBelow(6);
    // ~12% abandoned below the root, so the counted-children rule is exercised.
    const abandoned = parentKey !== null && rand() < 0.12;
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
      const branching = depth === 0 ? intBelow(14) : intBelow(5);
      for (let i = 0; i < branching; i += 1) addNode(key, depth + 1);
    }
    return key;
  };

  const rootKey = addNode(null, 0);
  return { pieces, rootKey, maxDepth };
}

/** Every key's depth below the root, read off the generated edges alone. */
export function depthsOf(tree: GeneratedTree): Map<string, number> {
  const parentOf = new Map<string, string | null>(
    tree.pieces.map((p) => [p.pieceKey, p.parentKey]),
  );
  const depths = new Map<string, number>();
  const depthOf = (key: string): number => {
    const seen = depths.get(key);
    if (seen !== undefined) return seen;
    const parent = parentOf.get(key) ?? null;
    const depth = parent === null || !parentOf.has(parent) ? 0 : depthOf(parent) + 1;
    depths.set(key, depth);
    return depth;
  };
  for (const p of tree.pieces) depthOf(p.pieceKey);
  return depths;
}

/** Keys that hold at least one child in the generated tree. */
export function childrenByParent(tree: GeneratedTree): Map<string, string[]> {
  const children = new Map<string, string[]>();
  for (const p of tree.pieces) {
    if (p.parentKey === null) continue;
    const bucket = children.get(p.parentKey) ?? [];
    bucket.push(p.pieceKey);
    children.set(p.parentKey, bucket);
  }
  return children;
}

/** Keys with no child: the leaves a split can be applied to. */
export function leafKeysOf(tree: GeneratedTree): string[] {
  const children = childrenByParent(tree);
  return tree.pieces.map((p) => p.pieceKey).filter((key) => !children.has(key));
}
