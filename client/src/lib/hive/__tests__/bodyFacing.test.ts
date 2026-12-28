/**
 * Facing is a pure function of the body's path delta (spec R1, criterion 1).
 *
 * Written before `bodyAnimation.ts` exists, so this suite is red on the import
 * until the module lands. The HOLD half of criterion 1 cannot live here — a pure
 * function cannot hold state — and is asserted on the motion hook in
 * `components/dashboard/hive/__tests__/floorBodyFacing.test.tsx`.
 */

import { HIVE_INITIAL_FACING, facingFor } from "../bodyAnimation";
import { DIRECTION_ORDER } from "../spriteBundle/fallback";
import type { HiveDirection } from "../spriteBundle/types";

const HERE = { x: 4, y: 9 };

/** Screen axes: y grows downward, so a smaller y is north. */
const CARDINALS: [string, { x: number; y: number }, HiveDirection][] = [
  ["two tiles east", { x: 6, y: 9 }, "east"],
  ["two tiles west", { x: 2, y: 9 }, "west"],
  ["five tiles north (y decreases)", { x: 4, y: 4 }, "north"],
  ["five tiles south (y increases)", { x: 4, y: 14 }, "south"],
  ["one tile east", { x: 5, y: 9 }, "east"],
  ["one tile north", { x: 4, y: 8 }, "north"],
];

describe("facingFor: the four cardinal deltas (R1)", () => {
  it.each(CARDINALS)("%s faces %s", (_label, to, expected) => {
    expect(facingFor(HERE, to)).toBe(expected);
  });

  it("returns only the four bundle directions, never a diagonal", () => {
    // The bundle contract has four directions (types.ts:1); a fifth would resolve
    // to nothing in `resolveAnimation` and the body would draw empty.
    for (const [, to] of CARDINALS) {
      expect(DIRECTION_ORDER).toContain(facingFor(HERE, to));
    }
  });

  it("takes the dominant axis, not the first non-zero one", () => {
    // Mutation guard: an implementation that tests dx first and returns on any
    // non-zero dx reads a mostly-northward step as 'east'.
    expect(facingFor(HERE, { x: 5, y: 1 })).toBe("north");
    expect(facingFor(HERE, { x: 3, y: 17 })).toBe("south");
    expect(facingFor(HERE, { x: 12, y: 10 })).toBe("east");
    expect(facingFor(HERE, { x: -4, y: 8 })).toBe("west");
  });

  it("does not swap the sign of either axis", () => {
    // Mutation guard: flipping one comparison gives a body that walks east and
    // faces west, which looks like a bug in the art rather than in the maths.
    expect(facingFor({ x: 0, y: 0 }, { x: 1, y: 0 })).toBe("east");
    expect(facingFor({ x: 1, y: 0 }, { x: 0, y: 0 })).toBe("west");
    expect(facingFor({ x: 0, y: 1 }, { x: 0, y: 0 })).toBe("north");
    expect(facingFor({ x: 0, y: 0 }, { x: 0, y: 1 })).toBe("south");
  });
});

describe("facingFor: the declared tie rule for a diagonal (R1)", () => {
  // `findPathTiles` emits 4-connected tiles, so a perfect diagonal is not expected;
  // the rule is declared and asserted anyway so the function is total and
  // deterministic rather than accidentally axis-ordered.
  const DIAGONALS: [string, { x: number; y: number }, HiveDirection][] = [
    ["south-east", { x: 7, y: 12 }, "east"],
    ["north-east", { x: 7, y: 6 }, "east"],
    ["south-west", { x: 1, y: 12 }, "west"],
    ["north-west", { x: 1, y: 6 }, "west"],
  ];

  it.each(DIAGONALS)("a perfect %s diagonal resolves to %s", (_label, to, expected) => {
    expect(facingFor(HERE, to)).toBe(expected);
  });

  it("resolves an equal-magnitude delta the same way every time it is asked", () => {
    // Determinism, stated as an assertion: the tie must not depend on call order,
    // a cached previous answer, or Math.random.
    const answers = new Set(
      Array.from({ length: 8 }, () => facingFor({ x: 2, y: 2 }, { x: 5, y: 5 })),
    );
    expect([...answers]).toEqual(["east"]);
  });
});

describe("facingFor: no movement (R1)", () => {
  it("returns null for a zero delta so the caller can hold what it had", () => {
    // The criterion's whole point: null is not 'south'. An implementation that
    // returned a default here would reset a body that walked east the moment it
    // stopped, and the hook-level hold test could never catch it on its own.
    expect(facingFor(HERE, { ...HERE })).toBeNull();
    expect(facingFor({ x: 0, y: 0 }, { x: 0, y: 0 })).toBeNull();
  });

  it("does not mutate either argument", () => {
    const from = { x: 4, y: 9 };
    const to = { x: 6, y: 9 };
    facingFor(from, to);
    expect(from).toEqual({ x: 4, y: 9 });
    expect(to).toEqual({ x: 6, y: 9 });
  });
});

describe("the initial facing (R1)", () => {
  it("is south, matching the bundle fallback's own direction", () => {
    // fallback.ts:69 resolves a standing pose in 'south'; a different initial
    // facing would make a never-walked body ask for a direction the example
    // bundle substitutes, which reads as a missing animation rather than a pose.
    const initial: HiveDirection = HIVE_INITIAL_FACING;
    expect(initial).toBe("south");
  });
});
