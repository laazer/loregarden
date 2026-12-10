// R3 — own volume, the roll-up over COUNTED children, and the basis that
// discloses whether the mass is evidenced at all.
import {
  UNESTIMATED_VOLUME,
  buildConstructionGrammar,
  isEstimated,
  ownVolumeOf,
  rollUpVolume,
} from "../index";
import type { ConstructionPiece } from "../index";
import { piece } from "./pieceFactory";

function leaf(key: string, parentKey: string | null, extra: Partial<ConstructionPiece> = {}) {
  return piece({ pieceKey: key, parentKey, label: key, ticketExternalId: key, ...extra });
}

describe("UNESTIMATED_VOLUME (AC-5, AC-R3.1)", () => {
  it("is one cycle and is exported from the public surface", () => {
    expect(UNESTIMATED_VOLUME).toBe(1);
  });
});

describe("own volume (AC-R3.2 – AC-R3.4)", () => {
  it("is the named default, basis unestimated, for a leaf with no estimate", () => {
    const result = buildConstructionGrammar({ pieces: [leaf("a", null)], rootKey: "a" });
    expect(result.pieces[0].volume).toBe(UNESTIMATED_VOLUME);
    expect(result.pieces[0].volumeBasis).toBe("unestimated");
  });

  it("is the midpoint of the estimate bounds when estimated", () => {
    expect(ownVolumeOf({ estimateLowCycles: 2, estimateHighCycles: 4 })).toBe(3);
    const result = buildConstructionGrammar({
      pieces: [leaf("a", null, { estimateLowCycles: 2, estimateHighCycles: 4 })],
      rootKey: "a",
    });
    expect(result.pieces[0].volume).toBe(3);
    expect(result.pieces[0].volumeBasis).toBe("estimated");
    expect(result.pieces[0].ownEstimateVolume).toBe(3);
  });

  // AC-R3.4 — the floor changes the mass, never the basis. A zero-volume piece
  // would be drawn as nothing at all.
  it("floors a zero midpoint at UNESTIMATED_VOLUME but still reports basis estimated", () => {
    const result = buildConstructionGrammar({
      pieces: [leaf("a", null, { estimateLowCycles: 0, estimateHighCycles: 0 })],
      rootKey: "a",
    });
    expect(result.pieces[0].volume).toBe(UNESTIMATED_VOLUME);
    expect(result.pieces[0].volumeBasis).toBe("estimated");
  });

  // BREAK / matrix: a mutant testing only `estimateLowCycles !== null` reports
  // a half-estimated or corrupt piece as evidenced mass. Each row below is a
  // piece that MUST read as unestimated.
  it.each([
    ["only the low bound", 2, null],
    ["only the high bound", null, 4],
    ["low above high", 5, 1],
    ["a negative bound", -3, 4],
    ["an infinite bound", 1, Number.POSITIVE_INFINITY],
    ["a NaN bound", Number.NaN, 4],
  ])("treats %s as unestimated", (_label, low, high) => {
    const fields = { estimateLowCycles: low, estimateHighCycles: high };
    expect(isEstimated(fields)).toBe(false);
    expect(ownVolumeOf(fields)).toBe(UNESTIMATED_VOLUME);
  });

  it("treats both bounds present and ordered as estimated", () => {
    expect(isEstimated({ estimateLowCycles: 1, estimateHighCycles: 1 })).toBe(true);
    expect(isEstimated({ estimateLowCycles: 0, estimateHighCycles: 8 })).toBe(true);
  });

  it("leaves ownEstimateVolume null for an unestimated piece", () => {
    const result = buildConstructionGrammar({ pieces: [leaf("a", null)], rootKey: "a" });
    expect(result.pieces[0].ownEstimateVolume).toBeNull();
  });
});

describe("the roll-up fold (AC-R3.5)", () => {
  const estimated = { estimateLowCycles: 2, estimateHighCycles: 2 };
  const unestimated = { estimateLowCycles: null, estimateHighCycles: null };

  it("treats a piece with no counted children as a leaf", () => {
    expect(rollUpVolume(unestimated, [])).toEqual({
      volume: UNESTIMATED_VOLUME,
      volumeBasis: "unestimated",
      countedLeafCount: 1,
      ownEstimateVolume: null,
      expanded: false,
    });
  });

  it("sums counted children and marks itself expanded", () => {
    const child = rollUpVolume(unestimated, []);
    const parent = rollUpVolume(unestimated, [child, child, child]);
    expect(parent.volume).toBe(3);
    expect(parent.countedLeafCount).toBe(3);
    expect(parent.expanded).toBe(true);
  });

  it("reads basis estimated, unestimated or mixed from its counted children", () => {
    const e = rollUpVolume(estimated, []);
    const u = rollUpVolume(unestimated, []);
    expect(rollUpVolume(unestimated, [e, e]).volumeBasis).toBe("estimated");
    expect(rollUpVolume(unestimated, [u, u]).volumeBasis).toBe("unestimated");
    expect(rollUpVolume(unestimated, [e, u]).volumeBasis).toBe("mixed");
    // Order must not decide it: a mutant reading only the first child passes
    // the two rows above.
    expect(rollUpVolume(unestimated, [u, e]).volumeBasis).toBe("mixed");
  });

  // BREAK: "mixed" must survive a level. A mutant computing basis from the
  // immediate children's basis values with `every(b => b === "estimated")`
  // collapses a deeper mix into "mixed" correctly, but one using `some` or
  // comparing only two levels does not.
  it("carries a mix up through a grandparent", () => {
    const mixedChild = rollUpVolume(unestimated, [
      rollUpVolume(estimated, []),
      rollUpVolume(unestimated, []),
    ]);
    const allEstimated = rollUpVolume(unestimated, [rollUpVolume(estimated, [])]);
    expect(rollUpVolume(unestimated, [mixedChild, allEstimated]).volumeBasis).toBe("mixed");
    expect(rollUpVolume(unestimated, [allEstimated, allEstimated]).volumeBasis).toBe("estimated");
  });

  it("keeps the parent's own estimate beside the sum rather than renormalising to it", () => {
    const child = rollUpVolume(unestimated, []);
    const parent = rollUpVolume({ estimateLowCycles: 100, estimateHighCycles: 100 }, [child, child]);
    // The sum is the drawn mass; the parent's own number is carried beside it.
    expect(parent.volume).toBe(2);
    expect(parent.ownEstimateVolume).toBe(100);
  });
});

describe("abandoned mass is excluded from the sum (AC-10, AC-R5.1)", () => {
  it("sums only the counted children of an assembly", () => {
    const result = buildConstructionGrammar({
      pieces: [
        leaf("root", null),
        leaf("kept-1", "root"),
        leaf("kept-2", "root"),
        leaf("gone", "root", { state: "wont_do" }),
      ],
      rootKey: "root",
    });
    const root = result.byKey.get("root");
    expect(root?.volume).toBe(2);
    expect(root?.countedLeafCount).toBe(2);
    // The abandoned piece still carries its own mass so a consumer can show it.
    expect(result.byKey.get("gone")?.volume).toBe(UNESTIMATED_VOLUME);
    expect(result.byKey.get("gone")?.countedLeafCount).toBe(1);
  });

  it("counts a held piece: held work is still planned work (AC-R5.2)", () => {
    const result = buildConstructionGrammar({
      pieces: [
        leaf("root", null),
        leaf("kept", "root"),
        leaf("held", "root", { state: "blocked", blockingIssues: "Upstream failed." }),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("root")?.volume).toBe(2);
    expect(result.byKey.get("root")?.countedLeafCount).toBe(2);
  });

  // BREAK: excluding `parked`, `blocked` or `done` alongside `wont_do` is the
  // easiest over-reach, and the test above only catches the `blocked` case.
  it.each(["backlog", "in_progress", "parked", "done", "blocked"] as const)(
    "counts a child in state %s",
    (state) => {
      const result = buildConstructionGrammar({
        pieces: [leaf("root", null), leaf("child", "root", { state })],
        rootKey: "root",
      });
      expect(result.byKey.get("root")?.volume).toBe(1);
      expect(result.byKey.get("root")?.expanded).toBe(true);
    },
  );

  // AC-R3.8 — summing to zero would make the assembly vanish.
  it("falls back to its own mass when every child is abandoned", () => {
    const result = buildConstructionGrammar({
      pieces: [
        leaf("root", null),
        leaf("gone-1", "root", { state: "wont_do" }),
        leaf("gone-2", "root", { state: "wont_do" }),
      ],
      rootKey: "root",
    });
    const root = result.byKey.get("root");
    expect(root?.volume).toBe(UNESTIMATED_VOLUME);
    expect(root?.countedLeafCount).toBe(1);
    expect(root?.expanded).toBe(false);
  });

  // BREAK: a roll-up that only looks one level down reports the grandparent's
  // volume as its child count rather than its counted LEAF count.
  it("rolls up through three levels", () => {
    const result = buildConstructionGrammar({
      pieces: [
        leaf("root", null),
        leaf("mid-1", "root"),
        leaf("mid-2", "root"),
        leaf("leaf-a", "mid-1"),
        leaf("leaf-b", "mid-1"),
        leaf("leaf-c", "mid-2"),
      ],
      rootKey: "root",
    });
    expect(result.byKey.get("mid-1")?.volume).toBe(2);
    expect(result.byKey.get("root")?.volume).toBe(3);
    expect(result.byKey.get("root")?.countedLeafCount).toBe(3);
  });

  // BREAK: input order must not decide the roll-up. A single forward pass over
  // `pieces` computes a parent before its children when the children come last.
  it("does not depend on input order", () => {
    const pieces = [leaf("leaf-a", "mid"), leaf("mid", "root"), leaf("root", null)];
    const result = buildConstructionGrammar({ pieces, rootKey: "root" });
    expect(result.byKey.get("root")?.volume).toBe(1);
    expect(result.byKey.get("mid")?.expanded).toBe(true);
    // Input order is preserved in the emitted list even though the fold is not
    // in that order.
    expect(result.pieces.map((p) => p.pieceKey)).toEqual(["leaf-a", "mid", "root"]);
  });
});
