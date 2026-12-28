/**
 * One tiered clock for the whole floor, decided by a pure function.
 *
 * `lg-hive-workplace-900`, requirement **R25-a**. `HiveCssAgent` used to open one
 * uncapped `requestAnimationFrame` loop *per body* and call `applyPosition()` every
 * frame even standing still — twelve loops repainting a static office. The rate is a
 * decision, so it is a function, and the function takes every input as a parameter:
 * no `Date.now()`, no DOM, no refs.
 *
 * The third tier parks at 0 rather than idling at clalt's ~2 fps: `motion_v1.md`
 * forbids an ambient loop, and a DOM/CSS floor has nothing to recompute when
 * nothing moves (clalt, MIT, @12c980c9514a, docs/office.md 'Battery').
 *
 * `lg-hive-office-2783`, spec **R6** / design **D6** adds the fourth input. A body
 * at its desk can now be stepping sprite frames while standing perfectly still, so
 * `anyMoving` no longer answers 'is there anything to recompute'. `anyStepping` is
 * narrow on purpose: a body in a STEPPING state (walking or working, D5) whose
 * resolved animation has MORE THAN ONE frame. The guard is the whole point — in the
 * contract example `typing` is missing and falls back to a single-frame `idle`, so
 * an unguarded loop would spin at 15 fps with nothing on screen changing. Priced on
 * the live database: at least one run is live for 187.66 of 359.95 wall-clock hours
 * (52.1%) against a ~1.7% loop duty cycle today, so the guard is what keeps a ~30x
 * duty-cycle increase off a surface the operator keeps open all day.
 */

import fs from "node:fs";
import path from "node:path";

import { selectFrameRate } from "../frameRate";

type Case = {
  interacting: boolean;
  anyMoving: boolean;
  anyStepping: boolean;
  reducedMotion: boolean;
};

function expectedFor({ interacting, anyMoving, anyStepping, reducedMotion }: Case): 60 | 15 | 0 {
  if (reducedMotion) return 0;
  if (interacting) return 60;
  if (anyMoving || anyStepping) return 15;
  return 0;
}

/** The full cross-product — no case left unasserted. Four booleans is sixteen cases. */
const MATRIX: [Case, 60 | 15 | 0][] = [false, true].flatMap((interacting) =>
  [false, true].flatMap((anyMoving) =>
    [false, true].flatMap((anyStepping) =>
      [false, true].map((reducedMotion): [Case, 60 | 15 | 0] => {
        const input = { interacting, anyMoving, anyStepping, reducedMotion };
        return [input, expectedFor(input)];
      }),
    ),
  ),
);

describe("selectFrameRate", () => {
  it.each(MATRIX)("%j selects %i fps", (input, expected) => {
    expect(selectFrameRate(input)).toBe(expected);
  });

  it("asserts the whole input domain", () => {
    // The requirement is that no case is left out, so the count is itself an
    // assertion: four booleans is sixteen cases.
    expect(MATRIX).toHaveLength(16);
    const seen = new Set(
      MATRIX.map(([i]) => `${i.interacting}|${i.anyMoving}|${i.anyStepping}|${i.reducedMotion}`),
    );
    expect(seen.size).toBe(16);
  });

  it("parks rather than idling: the floor tier is exactly zero", () => {
    // clalt's surveyed answer is ~2 fps. The departure is deliberate, and a
    // reviewer reverting it has to change this line.
    expect(
      selectFrameRate({
        interacting: false,
        anyMoving: false,
        anyStepping: false,
        reducedMotion: false,
      }),
    ).toBe(0);
  });

  it("parks while a live body is at its desk with nothing stepping (D6)", () => {
    // The measured cost the guard exists to refuse. `anyStepping` is already
    // false for a live run whose resolved animation has ONE frame — the contract
    // example's `typing`, which falls back to a single-frame idle — so the loop
    // must stay parked. This is the case the plan's 'keep the loop alive while
    // any run is running' would have run at 15 fps for 52.1% of wall clock.
    const atDesk = {
      interacting: false,
      anyMoving: false,
      anyStepping: false,
      reducedMotion: false,
    };
    expect(selectFrameRate(atDesk)).toBe(0);
    expect(selectFrameRate({ ...atDesk, anyStepping: true })).toBe(15);
  });

  it("wakes at 15 for a stepping body that is not moving across the floor", () => {
    // A working body steps `typing` while standing still, so `anyMoving` is false
    // and the loop must still run. Mutation guard: dropping the new input, or
    // ANDing it with anyMoving instead of ORing, leaves a frozen desk pose.
    expect(
      selectFrameRate({
        interacting: false,
        anyMoving: false,
        anyStepping: true,
        reducedMotion: false,
      }),
    ).toBe(15);
  });

  it("prefers interaction over movement and over stepping, not the other way round", () => {
    // Mutation guard: swapping the branches gives 15 while the operator is
    // dragging over a still floor, which is the one case 60 exists for.
    expect(
      selectFrameRate({
        interacting: true,
        anyMoving: false,
        anyStepping: false,
        reducedMotion: false,
      }),
    ).toBe(60);
    expect(
      selectFrameRate({
        interacting: false,
        anyMoving: true,
        anyStepping: false,
        reducedMotion: false,
      }),
    ).toBe(15);
    expect(
      selectFrameRate({
        interacting: false,
        anyMoving: false,
        anyStepping: true,
        reducedMotion: false,
      }),
    ).toBe(15);
  });

  it("lets reduced motion win over stepping as well as over the other two", () => {
    // R6: reducedMotion still wins and still returns 0. Added as its own case
    // because the new input is the one a reviewer would rank above it by mistake.
    for (const input of MATRIX.map(([i]) => i).filter((i) => i.reducedMotion)) {
      expect(selectFrameRate(input)).toBe(0);
    }
  });

  it("is pure: the same input gives the same answer, with no clock or DOM", () => {
    const input = { interacting: false, anyMoving: true, anyStepping: false, reducedMotion: false };
    expect(selectFrameRate(input)).toBe(selectFrameRate(input));
  });

  it("returns only the three declared tiers", () => {
    for (const [input] of MATRIX) {
      expect([0, 15, 60]).toContain(selectFrameRate(input));
    }
  });

  it("states D6's rule and its measured cost in the module's own header", () => {
    // D6's note: frameRate.ts's header argues at length for parking at 0 and must
    // be AMENDED rather than quietly contradicted. A reader who finds the header
    // claiming the loop only runs while something walks has been misled.
    const text = fs.readFileSync(path.resolve(__dirname, "../frameRate.ts"), "utf8");
    expect(text).toMatch(/lg-hive-office-2783/);
    expect(text).toMatch(/52\.1%/);
    expect(text).toMatch(/more than one frame|MORE THAN ONE/i);
  });
});
