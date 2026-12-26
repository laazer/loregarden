/**
 * One tiered clock for the whole floor, decided by a pure function.
 *
 * `lg-hive-workplace-900`, requirement **R25-a**. Today `HiveCssAgent.tsx:142`
 * opens one uncapped `requestAnimationFrame` loop *per body* and calls
 * `applyPosition()` every frame even standing still — twelve loops repainting
 * a static office. The rate is a decision, so it is a function, and the
 * function takes every input as a parameter: no `Date.now()`, no DOM, no refs.
 *
 * The third tier parks at 0 rather than idling at clalt's ~2 fps: `motion_v1.md`
 * forbids an ambient loop, and a DOM/CSS floor has nothing to recompute when
 * nothing moves (clalt, MIT, @12c980c9514a, docs/office.md 'Battery').
 *
 * Written before the module exists.
 */

import { selectFrameRate } from "../frameRate";

type Case = {
  interacting: boolean;
  anyMoving: boolean;
  reducedMotion: boolean;
};

/** The full cross-product — no case left unasserted. */
const MATRIX: [Case, 60 | 15 | 0][] = [
  [{ interacting: false, anyMoving: false, reducedMotion: false }, 0],
  [{ interacting: false, anyMoving: true, reducedMotion: false }, 15],
  [{ interacting: true, anyMoving: false, reducedMotion: false }, 60],
  [{ interacting: true, anyMoving: true, reducedMotion: false }, 60],
  // Reduced motion wins over everything: under it there is no loop at all.
  [{ interacting: false, anyMoving: false, reducedMotion: true }, 0],
  [{ interacting: false, anyMoving: true, reducedMotion: true }, 0],
  [{ interacting: true, anyMoving: false, reducedMotion: true }, 0],
  [{ interacting: true, anyMoving: true, reducedMotion: true }, 0],
];

describe("selectFrameRate", () => {
  it.each(MATRIX)("%j selects %i fps", (input, expected) => {
    expect(selectFrameRate(input)).toBe(expected);
  });

  it("asserts the whole input domain", () => {
    // The requirement is that no case is left out, so the count is itself an
    // assertion: three booleans is eight cases.
    expect(MATRIX).toHaveLength(8);
    const seen = new Set(
      MATRIX.map(([input]) =>
        `${input.interacting}|${input.anyMoving}|${input.reducedMotion}`,
      ),
    );
    expect(seen.size).toBe(8);
  });

  it("parks rather than idling: the third tier is exactly zero", () => {
    // clalt's surveyed answer is ~2 fps. The departure is deliberate, and a
    // reviewer reverting it has to change this line.
    expect(selectFrameRate({ interacting: false, anyMoving: false, reducedMotion: false }))
      .toBe(0);
  });

  it("prefers interaction over movement, not the other way round", () => {
    // Mutation guard: swapping the two branches gives 15 while the operator is
    // dragging over a still floor, which is the one case 60 exists for.
    expect(selectFrameRate({ interacting: true, anyMoving: false, reducedMotion: false }))
      .toBe(60);
    expect(selectFrameRate({ interacting: false, anyMoving: true, reducedMotion: false }))
      .toBe(15);
  });

  it("is pure: the same input gives the same answer, with no clock or DOM", () => {
    const input = { interacting: false, anyMoving: true, reducedMotion: false };
    expect(selectFrameRate(input)).toBe(selectFrameRate(input));
  });

  it("returns only the three declared tiers", () => {
    for (const [input] of MATRIX) {
      expect([0, 15, 60]).toContain(selectFrameRate(input));
    }
  });
});
