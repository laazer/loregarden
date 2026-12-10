// AC-4 — `selectSupporting` states its admissible set once, and every edge it
// refuses carries a NAMED reason on the result rather than being dropped.
//
// Selection and geometry are separate modules on purpose. A `layoutConstruction`
// that took raw edges and filtered internally would make "only supporting
// dependencies change geometry" provable only by typing, which is not a proof:
// there would be no way to hand the layout a non-supporting edge and watch it
// change nothing.
import { buildConstructionGrammar, layoutConstruction, selectSupporting } from "../index";
import { SUPPORTING_REJECTION_REASONS } from "../index";
import type {
  ConstructionEdge,
  ConstructionGrammarResult,
  ConstructionPiece,
  SupportingRejectionReason,
} from "../index";
import { piece } from "./pieceFactory";

/**
 * Root, two assemblies, three leaves in A and two in B, plus one piece whose
 * parent is not in the set so the grammar floats it.
 *
 * Built once per test from this function, never shared, so no test can depend on
 * another having run.
 */
function fixture(): { pieces: ConstructionPiece[]; rootKey: string } {
  const rootKey = "r";
  const pieces: ConstructionPiece[] = [
    piece({ pieceKey: rootKey, label: "Root", ticketExternalId: "init-1", parentKey: "outside" }),
    piece({ pieceKey: "A", label: "A", ticketExternalId: "a", parentKey: rootKey }),
    piece({ pieceKey: "B", label: "B", ticketExternalId: "b", parentKey: rootKey }),
    piece({ pieceKey: "a1", label: "a1", ticketExternalId: "a1", parentKey: "A" }),
    piece({ pieceKey: "a2", label: "a2", ticketExternalId: "a2", parentKey: "A" }),
    piece({ pieceKey: "a3", label: "a3", ticketExternalId: "a3", parentKey: "A" }),
    piece({ pieceKey: "b1", label: "b1", ticketExternalId: "b1", parentKey: "B" }),
    piece({ pieceKey: "b2", label: "b2", ticketExternalId: "b2", parentKey: "B" }),
    piece({ pieceKey: "lost", label: "lost", ticketExternalId: "lost", parentKey: "gone" }),
  ];
  return { pieces, rootKey };
}

function grammarOf(): ConstructionGrammarResult {
  const tree = fixture();
  return buildConstructionGrammar({ pieces: tree.pieces, rootKey: tree.rootKey });
}

/** `dependent` waits for `prerequisite`, which is the direction the server stores. */
function dependsOn(dependent: string, prerequisite: string): ConstructionEdge {
  return { fromKey: dependent, toKey: prerequisite, kind: "depends_on" };
}

function reasonFor(
  edges: readonly ConstructionEdge[],
  edge: ConstructionEdge,
): SupportingRejectionReason | undefined {
  const selection = selectSupporting(edges, grammarOf());
  return selection.rejected.find(
    (r) => r.edge.fromKey === edge.fromKey && r.edge.toKey === edge.toKey && r.edge.kind === edge.kind,
  )?.reason;
}

describe("the admissible supporting set (AC-4)", () => {
  it("admits a same-assembly prerequisite between two non-floating pieces", () => {
    const edge = dependsOn("a2", "a1");
    const selection = selectSupporting([edge], grammarOf());
    expect(selection.rejected).toEqual([]);
    expect(selection.edges).toEqual([
      { prerequisiteKey: "a1", dependentKey: "a2", assemblyKey: "A" },
    ]);
  });

  it("admits nothing from an empty edge list", () => {
    const selection = selectSupporting([], grammarOf());
    expect(selection.edges).toEqual([]);
    expect(selection.rejected).toEqual([]);
  });

  // The emitted supporting edge names the ASSEMBLY, because the layer DAG is
  // per-assembly: a layer that counted a path across two assemblies would make
  // one assembly's geometry a function of another's edges.
  it("names the shared assembly on every admitted edge", () => {
    const selection = selectSupporting([dependsOn("a3", "a1"), dependsOn("b2", "b1")], grammarOf());
    expect(selection.edges.map((e) => e.assemblyKey).sort()).toEqual(["A", "B"]);
  });
});

describe("every refusal carries its own named reason (AC-4)", () => {
  // One row per rejection reason. AC-4 names five; two more are named because an
  // edge the selector cannot place must still say why, and "dropped because it
  // referenced a key we never heard of" is the one a transport change produces.
  it("refuses a `related` edge, which is symmetric and orders nothing", () => {
    const edge: ConstructionEdge = { fromKey: "a1", toKey: "a2", kind: "related" };
    expect(reasonFor([edge], edge)).toBe("related_not_ordered");
  });

  // The client transport carries `dependencies` and `dependents` as the two
  // DIRECTIONS of one stored edge, so every `dependents` row has a `depends_on`
  // twin recorded on the other piece. Admitting the mirror would double every
  // edge and close a two-cycle on itself, so the kind is refused outright —
  // including when its twin is absent from this call's list, because the twin's
  // existence is a fact about the transport, not about the array handed in.
  it("refuses a `dependents` mirror, even when its twin is not in the list", () => {
    const edge: ConstructionEdge = { fromKey: "a1", toKey: "a2", kind: "dependents" };
    expect(reasonFor([edge], edge)).toBe("mirrored_dependent");
    const withTwin: ConstructionEdge[] = [dependsOn("a2", "a1"), edge];
    expect(reasonFor(withTwin, edge)).toBe("mirrored_dependent");
    expect(selectSupporting(withTwin, grammarOf()).edges).toHaveLength(1);
  });

  it("refuses an edge whose endpoint is not in the piece set", () => {
    const edge = dependsOn("a1", "never-heard-of-it");
    expect(reasonFor([edge], edge)).toBe("endpoint_missing");
    const other = dependsOn("never-heard-of-it", "a1");
    expect(reasonFor([other], other)).toBe("endpoint_missing");
  });

  // ORDER MATTERS between these two branches and is pinned here. A floating
  // piece's `assemblyKey` is ITSELF, so a floating endpoint is always also
  // cross-assembly; if the cross-assembly branch ran first, `floating_endpoint`
  // would be unreachable and the declared reason set would be a lie.
  it("refuses an edge touching a floating piece as floating, not as cross-assembly", () => {
    const grammar = grammarOf();
    expect(grammar.byKey.get("lost")?.floating).toBe(true);
    const edge = dependsOn("a1", "lost");
    expect(reasonFor([edge], edge)).toBe("floating_endpoint");
    const other = dependsOn("lost", "a1");
    expect(reasonFor([other], other)).toBe("floating_endpoint");
  });

  it("refuses a prerequisite that crosses an assembly boundary", () => {
    const edge = dependsOn("b1", "a1");
    expect(reasonFor([edge], edge)).toBe("cross_assembly");
    // The root and a leaf are also different assemblies.
    const toRoot = dependsOn("a1", "r");
    expect(reasonFor([toRoot], toRoot)).toBe("cross_assembly");
  });

  it("refuses a second copy of an edge it already admitted", () => {
    const edge = dependsOn("a2", "a1");
    const selection = selectSupporting([edge, { ...edge }], grammarOf());
    expect(selection.edges).toHaveLength(1);
    expect(selection.rejected.map((r) => r.reason)).toEqual(["duplicate"]);
  });

  it("refuses the edge that would close a cycle, including a self-edge", () => {
    const cycle = [dependsOn("a2", "a1"), dependsOn("a3", "a2"), dependsOn("a1", "a3")];
    const selection = selectSupporting(cycle, grammarOf());
    expect(selection.edges).toHaveLength(2);
    expect(selection.rejected).toHaveLength(1);
    expect(selection.rejected[0].reason).toBe("would_cycle");
    const self = dependsOn("a1", "a1");
    expect(reasonFor([self], self)).toBe("would_cycle");
  });

  // BREAK: a declared reason no branch can produce is a reason that will later
  // be used for something else. Every value of the exported vocabulary is
  // reachable from this one fixture.
  it("reaches every declared rejection reason from one fixture", () => {
    const grammar = grammarOf();
    const edges: ConstructionEdge[] = [
      { fromKey: "a1", toKey: "a2", kind: "related" },
      { fromKey: "a1", toKey: "a2", kind: "dependents" },
      dependsOn("a1", "never-heard-of-it"),
      dependsOn("a1", "lost"),
      dependsOn("b1", "a1"),
      dependsOn("a2", "a1"),
      dependsOn("a2", "a1"),
      dependsOn("a3", "a2"),
      dependsOn("a1", "a3"),
    ];
    const produced = new Set(selectSupporting(edges, grammar).rejected.map((r) => r.reason));
    expect([...produced].sort()).toEqual([...SUPPORTING_REJECTION_REASONS].sort());
    expect(SUPPORTING_REJECTION_REASONS).toHaveLength(7);
    expect(Object.isFrozen(SUPPORTING_REJECTION_REASONS)).toBe(true);
    // And every edge is accounted for: admitted or refused, never dropped.
    const selection = selectSupporting(edges, grammar);
    expect(selection.edges.length + selection.rejected.length).toBe(edges.length);
  });

  // BREAK: "whose addition keeps the subgraph acyclic" is order-dependent, so
  // WHICH edge closes the cycle depends on the order the edges are considered
  // in. Considering them in input order would make the selection — and so the
  // geometry — a function of the transport's array order, which is exactly the
  // defect AC-1 exists to catch.
  it("selects the same edges whatever order the edge list arrives in", () => {
    const grammar = grammarOf();
    const cycle = [dependsOn("a2", "a1"), dependsOn("a3", "a2"), dependsOn("a1", "a3")];
    const expected = JSON.stringify(selectSupporting(cycle, grammar));
    for (const permuted of [
      [cycle[1], cycle[2], cycle[0]],
      [cycle[2], cycle[0], cycle[1]],
      [cycle[2], cycle[1], cycle[0]],
      [cycle[0], cycle[2], cycle[1]],
      [cycle[1], cycle[0], cycle[2]],
    ]) {
      expect(JSON.stringify(selectSupporting(permuted, grammar))).toBe(expected);
    }
  });

  it("does not mutate the edge list it was handed", () => {
    const edges: ConstructionEdge[] = [dependsOn("a3", "a2"), dependsOn("a2", "a1")];
    const before = JSON.stringify(edges);
    selectSupporting(edges, grammarOf());
    expect(JSON.stringify(edges)).toBe(before);
  });
});

describe("only supporting dependencies change geometry (AC-4)", () => {
  it("is byte-identical when a non-supporting edge is added to edges", () => {
    const grammar = grammarOf();
    const supportingEdges: ConstructionEdge[] = [dependsOn("a2", "a1")];
    const before = JSON.stringify(
      layoutConstruction(grammar, {
        supporting: selectSupporting(supportingEdges, grammar).edges,
      }),
    );
    const withNoise: ConstructionEdge[] = [
      ...supportingEdges,
      { fromKey: "a1", toKey: "b1", kind: "related" },
      { fromKey: "a1", toKey: "a2", kind: "dependents" },
      dependsOn("b1", "a1"),
      dependsOn("a1", "lost"),
      dependsOn("a1", "never-heard-of-it"),
    ];
    const after = JSON.stringify(
      layoutConstruction(grammar, { supporting: selectSupporting(withNoise, grammar).edges }),
    );
    expect(after).toBe(before);
  });

  // The layer is the LONGEST path to the piece in its assembly's supporting DAG,
  // so a diamond does not report the short way round.
  it("sets supportLayer to the longest path in the assembly's supporting DAG", () => {
    const grammar = grammarOf();
    const chain = selectSupporting(
      [dependsOn("a2", "a1"), dependsOn("a3", "a2"), dependsOn("a3", "a1")],
      grammar,
    );
    expect(chain.edges).toHaveLength(3);
    const laid = layoutConstruction(grammar, { supporting: chain.edges });
    expect(laid.byKey.get("a1")?.supportLayer).toBe(0);
    expect(laid.byKey.get("a2")?.supportLayer).toBe(1);
    // Two ways to a3: via a2 (2) and direct from a1 (1). The longest wins.
    expect(laid.byKey.get("a3")?.supportLayer).toBe(2);
    // Another assembly's pieces are untouched by A's edges.
    expect(laid.byKey.get("b1")?.supportLayer).toBe(0);
    expect(laid.byKey.get("b2")?.supportLayer).toBe(0);
    expect(laid.byKey.get("r")?.supportLayer).toBe(0);
  });

  // BREAK: a layer that is emitted and then multiplied by a zero step changes
  // no geometry at all, and every row above still passes. AC-4 says a supporting
  // dependency DOES change geometry, so the shift must be observable.
  it("moves a layered piece, so the layer is not emitted and then ignored", () => {
    const grammar = grammarOf();
    const edges = selectSupporting([dependsOn("a2", "a1"), dependsOn("a3", "a2")], grammar).edges;
    const plain = layoutConstruction(grammar);
    const shifted = layoutConstruction(grammar, { supporting: edges });
    expect(JSON.stringify(shifted.byKey.get("a2")?.position)).not.toBe(
      JSON.stringify(plain.byKey.get("a2")?.position),
    );
    expect(JSON.stringify(shifted.byKey.get("a3")?.position)).not.toBe(
      JSON.stringify(plain.byKey.get("a3")?.position),
    );
    // The layer-0 prerequisite does not move, and neither does another assembly.
    expect(JSON.stringify(shifted.byKey.get("a1")?.position)).toBe(
      JSON.stringify(plain.byKey.get("a1")?.position),
    );
    expect(JSON.stringify(shifted.byKey.get("b1")?.position)).toBe(
      JSON.stringify(plain.byKey.get("b1")?.position),
    );
    // A4: the shift stays inside the parent frame, so UX-6's containment holds
    // with supporting edges too.
    const assembly = shifted.byKey.get("A");
    for (const key of ["a1", "a2", "a3"]) {
      const child = shifted.byKey.get(key);
      expect(child?.footprint.x).toBeGreaterThanOrEqual((assembly?.footprint.x ?? 0) - 1e-9);
      expect(child?.footprint.y).toBeGreaterThanOrEqual((assembly?.footprint.y ?? 0) - 1e-9);
    }
  });

  it("is byte-identical under a reordered supporting list", () => {
    const grammar = grammarOf();
    const edges = selectSupporting([dependsOn("a2", "a1"), dependsOn("a3", "a2")], grammar).edges;
    const forward = JSON.stringify(layoutConstruction(grammar, { supporting: edges }));
    const backward = JSON.stringify(
      layoutConstruction(grammar, { supporting: [...edges].reverse() }),
    );
    expect(backward).toBe(forward);
  });
});
