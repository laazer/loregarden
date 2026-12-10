/**
 * Supporting selection — which dependency edges are allowed to become
 * geometry, and a NAMED reason for every one that is not.
 *
 * Kept in its own module, beside `layout.ts` rather than inside it, on purpose.
 * "Only supporting dependencies change geometry" is provable only if a caller
 * can hand the layout a NON-supporting edge and watch it change nothing; a
 * `layoutConstruction` that took raw edges and filtered internally would make
 * that criterion true by typing, which is not a proof.
 *
 * THE ADMISSIBLE SET, stated once, against which every rejection branch below
 * is checked rather than each branch carrying its own theory. An edge is
 * admitted when ALL of these hold:
 *   1. its `kind` is `depends_on` — the prerequisite direction, which orders
 *      two pieces. `related` orders nothing and `dependents` is a mirror;
 *   2. both endpoints name a piece in the grammar's set;
 *   3. neither endpoint is `floating`;
 *   4. the two endpoints share an `assemblyKey` — a layer counting a path
 *      across two assemblies would make one assembly's geometry a function of
 *      another assembly's edges;
 *   5. it is not a second copy of an edge already admitted;
 *   6. adding it keeps the within-assembly supporting subgraph acyclic.
 *
 * BRANCH ORDER IS LOAD-BEARING and is not free to change. A floating piece's
 * `assemblyKey` is ITSELF, so a floating endpoint is always ALSO cross-assembly:
 * if the `cross_assembly` branch ran before `floating_endpoint`, the latter
 * would be unreachable and `SUPPORTING_REJECTION_REASONS` would be a lie.
 *
 * ORDER OF THE EDGE LIST IS NOT load-bearing, and that is the harder half.
 * Keeping the subgraph acyclic is order-dependent — WHICH edge of a cycle is
 * refused depends on which was considered first — so the edges are sorted into
 * one canonical order before any of them is considered. Without that, the
 * selection, and so the geometry, would be a function of the order the
 * transport's array happened to arrive in, which is the defect AC-1 exists to
 * catch.
 *
 * THE EDGE INPUT IS DECLARED LOCALLY, as `pieceInput.ts` already declares the
 * piece input and for the same reason: these fields mirror the server's
 * `schemas.py` dependency rows, and today they reach the browser only on
 * `TicketDetail`. lg-construction-view-2896 is the ticket that widens the
 * client transport so an initiative's edges arrive with its pieces; until then
 * a caller builds `ConstructionEdge` values itself, and this module never
 * reaches for a client.
 *
 * WHICH dependencies are supporting on live data is lg-construction-view-2895's
 * decision, from the initiative's dependency shape. This module ships the
 * admissibility rule only, and `layout.ts` defaults `supporting` to empty.
 */
import type { ConstructionGrammarResult } from "./grammar";

/** The three edge kinds the server stores, mirroring `schemas.py`. */
export type ConstructionEdgeKind = "depends_on" | "dependents" | "related";

/**
 * One dependency edge as the transport carries it.
 *
 * For `depends_on`, `fromKey` is the DEPENDENT and `toKey` is the
 * PREREQUISITE — "from waits for to", which is the direction the server stores.
 */
export interface ConstructionEdge {
  fromKey: string;
  toKey: string;
  kind: ConstructionEdgeKind;
}

/** An admitted edge, naming the assembly whose layer DAG it belongs to. */
export interface SupportingEdge {
  prerequisiteKey: string;
  dependentKey: string;
  assemblyKey: string;
}

/**
 * Exactly seven reasons, frozen and in branch order.
 *
 * AC-4 named five. Two more are here because an edge the selector cannot place
 * must still say why, and AC-4 forbids dropping one in the same sentence:
 * `endpoint_missing` is what a transport change produces, and `duplicate` is
 * what an edge list carrying one stored edge twice produces.
 */
export const SUPPORTING_REJECTION_REASONS = Object.freeze([
  "related_not_ordered",
  "mirrored_dependent",
  "endpoint_missing",
  "floating_endpoint",
  "cross_assembly",
  "duplicate",
  "would_cycle",
] as const);

export type SupportingRejectionReason = (typeof SUPPORTING_REJECTION_REASONS)[number];

export interface SupportingRejection {
  edge: ConstructionEdge;
  reason: SupportingRejectionReason;
}

/** Admitted plus refused always accounts for every edge handed in. */
export interface SupportingSelection {
  edges: SupportingEdge[];
  rejected: SupportingRejection[];
}

/** Lexicographic on the three fields: one canonical order for any permutation. */
function compareEdges(a: ConstructionEdge, b: ConstructionEdge): number {
  if (a.fromKey !== b.fromKey) return a.fromKey < b.fromKey ? -1 : 1;
  if (a.toKey !== b.toKey) return a.toKey < b.toKey ? -1 : 1;
  if (a.kind !== b.kind) return a.kind < b.kind ? -1 : 1;
  return 0;
}

/**
 * True when `toKey` is already reachable from `fromKey` in the supporting
 * graph built so far, i.e. when adding `toKey -> fromKey` would close a cycle.
 */
function reaches(
  adjacency: ReadonlyMap<string, string[]>,
  fromKey: string,
  toKey: string,
): boolean {
  const seen = new Set<string>([fromKey]);
  const stack: string[] = [fromKey];
  while (stack.length > 0) {
    const next = stack.pop();
    if (next === undefined) continue;
    if (next === toKey) return true;
    for (const onward of adjacency.get(next) ?? []) {
      if (seen.has(onward)) continue;
      seen.add(onward);
      stack.push(onward);
    }
  }
  return false;
}

/**
 * Select the edges that may become geometry, and name a reason for the rest.
 *
 * Pure in `edges` and `grammar`: it reads both and mutates neither, and sorts a
 * copy rather than the caller's array.
 */
export function selectSupporting(
  edges: readonly ConstructionEdge[],
  grammar: ConstructionGrammarResult,
): SupportingSelection {
  const admitted: SupportingEdge[] = [];
  const rejected: SupportingRejection[] = [];
  /** prerequisite -> dependents, over the whole set; assemblies never share a key. */
  const adjacency = new Map<string, string[]>();
  const admittedKeys = new Set<string>();

  const refuse = (edge: ConstructionEdge, reason: SupportingRejectionReason): void => {
    rejected.push({ edge, reason });
  };

  for (const edge of [...edges].sort(compareEdges)) {
    if (edge.kind === "related") {
      refuse(edge, "related_not_ordered");
      continue;
    }
    // A `dependents` row is refused outright, twin present or not: the client
    // transport carries `dependencies` and `dependents` as the two DIRECTIONS
    // of one stored edge, so the twin's existence is a fact about the transport
    // rather than about the array handed in. Admitting the mirror would double
    // every edge and close a two-cycle on itself.
    if (edge.kind === "dependents") {
      refuse(edge, "mirrored_dependent");
      continue;
    }

    const dependent = grammar.byKey.get(edge.fromKey);
    const prerequisite = grammar.byKey.get(edge.toKey);
    if (dependent === undefined || prerequisite === undefined) {
      refuse(edge, "endpoint_missing");
      continue;
    }
    // BEFORE cross_assembly, and not after: see the branch-order note above.
    if (dependent.floating || prerequisite.floating) {
      refuse(edge, "floating_endpoint");
      continue;
    }
    if (dependent.assemblyKey !== prerequisite.assemblyKey) {
      refuse(edge, "cross_assembly");
      continue;
    }

    const identity = `${edge.toKey} ${edge.fromKey}`;
    if (admittedKeys.has(identity)) {
      refuse(edge, "duplicate");
      continue;
    }
    // A self-edge is its own cycle, and `reaches` would answer it on the
    // identity of its start rather than on an edge it was given.
    if (edge.fromKey === edge.toKey || reaches(adjacency, edge.fromKey, edge.toKey)) {
      refuse(edge, "would_cycle");
      continue;
    }

    admittedKeys.add(identity);
    admitted.push({
      prerequisiteKey: edge.toKey,
      dependentKey: edge.fromKey,
      assemblyKey: dependent.assemblyKey,
    });
    const onward = adjacency.get(edge.toKey) ?? [];
    onward.push(edge.fromKey);
    adjacency.set(edge.toKey, onward);
  }

  return { edges: admitted, rejected };
}
