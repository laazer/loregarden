/**
 * The typed state -> animation table (criterion 2, spec R2), frame choice from
 * scene time (R4), and the walk cadence derived from the one walk-speed value
 * (criterion 3, spec R5/D7).
 *
 * Written before `bodyAnimation.ts` exists. Criterion 2's five words are the
 * ticket's vocabulary, not the type's: `blocked` and `awaiting` are collapsed to
 * `waiting` by `motionForBody` (worldModel.ts:170-184) and `done` is `success`,
 * so the union this enumerates is the six members at worldModel.ts:42-48.
 */

import fs from "node:fs";
import path from "node:path";

import {
  BODY_ANIMATION,
  frameAt,
  frameDurationsMs,
  walkCycleMs,
} from "../bodyAnimation";
import { HIVE_WALK_STRIDE_TILES, HIVE_WALK_TILES_PER_S } from "../speed";
import { exampleBundle } from "../../../test/hiveBundleFixture";
import type { HiveAgentMotion } from "../worldModel";
import type { SpriteFrame } from "../spriteBundle/types";

/** Every member of the union, spelled out so a seventh makes this list wrong too. */
const EVERY_MOTION: HiveAgentMotion[] = [
  "idle",
  "walking",
  "working",
  "waiting",
  "success",
  "ghost",
];

const HIVE_LIB = path.resolve(__dirname, "..");
const HIVE_COMPONENTS = path.resolve(__dirname, "../../../components/dashboard/hive");

describe("BODY_ANIMATION: one entry per motion, no default arm (criterion 2, R2)", () => {
  it("has an entry for every member of HiveAgentMotion and no others", () => {
    expect(Object.keys(BODY_ANIMATION).sort()).toEqual([...EVERY_MOTION].sort());
  });

  it("maps each member to the name spec R2 fixes", () => {
    // Named here rather than derived, because the mapping IS the decision: a test
    // that recomputed it from the table would pass against any table at all.
    expect(BODY_ANIMATION.idle.animation).toBe("idle");
    expect(BODY_ANIMATION.walking.animation).toBe("walk");
    expect(BODY_ANIMATION.working.animation).toBe("typing");
    expect(BODY_ANIMATION.waiting.animation).toBe("reading");
    expect(BODY_ANIMATION.success.animation).toBe("idle");
    expect(BODY_ANIMATION.ghost.animation).toBe("idle");
  });

  it("targets only animations the example bundle's required_animations declares", () => {
    const required = exampleBundle().requiredAnimations;
    expect(required).toContain("idle");
    for (const motion of EVERY_MOTION) {
      expect(required).toContain(BODY_ANIMATION[motion].animation);
    }
  });

  it("leaves the two act animations unmapped", () => {
    // carry_folder and handoff are act animations with no HiveAgentMotion member;
    // lg-hive-office-2785 wires them. A table that reached for one here would be
    // claiming a state this ticket does not have.
    const mapped = EVERY_MOTION.map((m) => BODY_ANIMATION[m].animation);
    expect(mapped).not.toContain("carry_folder");
    expect(mapped).not.toContain("handoff");
  });

  it("steps walking and working only; the other four hold frame 0 (D5)", () => {
    const stepping = EVERY_MOTION.filter((m) => BODY_ANIMATION[m].steps);
    expect(stepping.sort()).toEqual(["walking", "working"]);
    // Stated the other way round too, so narrowing to walk-only (the plan's
    // fallback) or widening back to the plan's three both turn this red.
    expect(BODY_ANIMATION.waiting.steps).toBe(false);
    expect(BODY_ANIMATION.idle.steps).toBe(false);
    expect(BODY_ANIMATION.success.steps).toBe(false);
    expect(BODY_ANIMATION.ghost.steps).toBe(false);
  });

  it("is read by index with no `?? \"idle\"` anywhere it is read", () => {
    // Criterion 2 says 'no default arm and no `?? \'idle\'` at any call site'. A
    // table can be exhaustive and still be defeated by one coalescing call site,
    // which no assertion on the table itself can see. Two directories, read once.
    const offenders: string[] = [];
    const visit = (dir: string): void => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          visit(full);
          continue;
        }
        if (!/\.tsx?$/.test(entry.name)) continue;
        const text = fs.readFileSync(full, "utf8");
        // Cheap reject first: most files never mention a coalesce at all.
        if (!text.includes("??")) continue;
        if (/\?\?\s*["']idle["']/.test(text)) offenders.push(path.relative(HIVE_LIB, full));
      }
    };
    visit(HIVE_LIB);
    visit(HIVE_COMPONENTS);
    expect(offenders).toEqual([]);
  });
});

describe("frameAt: the frame index is a pure function of scene time (R4)", () => {
  const TWO = [100, 100];

  it("picks frame 0 at t=0", () => {
    expect(frameAt(TWO, 0, true)).toBe(0);
  });

  it("gives a boundary to the LATER frame", () => {
    // Off-by-one guard, both sides of the only boundary a two-frame cycle has.
    expect(frameAt(TWO, 99, true)).toBe(0);
    expect(frameAt(TWO, 100, true)).toBe(1);
    expect(frameAt(TWO, 199, true)).toBe(1);
  });

  it("wraps when loop is true and clamps to the last frame when it is false", () => {
    expect(frameAt(TWO, 200, true)).toBe(0);
    expect(frameAt(TWO, 350, true)).toBe(1);
    expect(frameAt(TWO, 200, false)).toBe(1);
    expect(frameAt(TWO, 10_000, false)).toBe(1);
  });

  it("wraps across many cycles without drifting", () => {
    // Mutation guard: an implementation that subtracts one cycle per call rather
    // than taking a modulus is correct for the first wrap and wrong after that.
    expect(frameAt(TWO, 200 * 17, true)).toBe(0);
    expect(frameAt(TWO, 200 * 17 + 150, true)).toBe(1);
  });

  it("holds frame 0 for a negative or zero elapsed time rather than indexing backwards", () => {
    expect(frameAt(TWO, -1, true)).toBe(0);
    expect(frameAt(TWO, -10_000, false)).toBe(0);
  });

  it("returns 0 for a single-frame animation at every time, looping or not", () => {
    expect(frameAt([200], 0, true)).toBe(0);
    expect(frameAt([200], 5_000, true)).toBe(0);
    expect(frameAt([200], 5_000, false)).toBe(0);
  });

  it("returns 0 for an empty frame list rather than NaN or -1", () => {
    // An index of -1 or NaN reaches the crop and writes a backgroundPosition the
    // browser ignores, so the body draws its top-left corner forever.
    expect(frameAt([], 0, true)).toBe(0);
    expect(frameAt([], 1_000, false)).toBe(0);
  });

  it("honours uneven authored durations rather than averaging them", () => {
    // The example's idle east is 150/150, but nothing in the schema requires equal
    // frames; an implementation dividing total by count passes on equal frames only.
    const uneven = [50, 250];
    expect(frameAt(uneven, 49, true)).toBe(0);
    expect(frameAt(uneven, 50, true)).toBe(1);
    expect(frameAt(uneven, 299, true)).toBe(1);
    expect(frameAt(uneven, 300, true)).toBe(0);
  });

  it("is pure: the same elapsed time gives the same frame", () => {
    expect(frameAt(TWO, 137, true)).toBe(frameAt(TWO, 137, true));
  });
});

describe("walk cadence comes from the one walk-speed value (criterion 3, R5/D7)", () => {
  const bundle = exampleBundle();
  const walkSouth = bundle.characters.pam!.animations.walk!.directions.south!;
  const walkFrames: readonly SpriteFrame[] = walkSouth.frames;

  it("has a stride constant declared beside the speed, since no bundle field carries one", () => {
    expect(Number.isFinite(HIVE_WALK_STRIDE_TILES)).toBe(true);
    expect(HIVE_WALK_STRIDE_TILES).toBeGreaterThan(0);
  });

  it("advances the foot anchor exactly one stride per full cycle, at the declared speed", () => {
    // Both values read from the constants: criterion 3 forbids a second literal.
    const cycleSeconds = walkCycleMs(walkFrames.length) / 1000;
    expect(cycleSeconds * HIVE_WALK_TILES_PER_S).toBeCloseTo(HIVE_WALK_STRIDE_TILES, 9);
  });

  it("holds the stride at every speed: halving the speed doubles the cycle", () => {
    // This is the assertion a durationMs-honouring build cannot pass. Authored
    // durations do not know the speed, so they cannot change with it.
    const full = walkCycleMs(walkFrames.length, HIVE_WALK_TILES_PER_S);
    const half = walkCycleMs(walkFrames.length, HIVE_WALK_TILES_PER_S / 2);
    expect(half).toBeCloseTo(full * 2, 9);
    const double = walkCycleMs(walkFrames.length, HIVE_WALK_TILES_PER_S * 2);
    expect(double).toBeCloseTo(full / 2, 9);
  });

  it("splits the cycle evenly across the frames the direction actually has", () => {
    // Mutation guard: scaling the cycle but keeping the authored per-frame split
    // still advances one stride per cycle, and still slides the feet inside it.
    const durations = frameDurationsMs("walk", walkFrames);
    expect(durations).toHaveLength(walkFrames.length);
    const cycle = walkCycleMs(walkFrames.length);
    for (const d of durations) expect(d).toBeCloseTo(cycle / walkFrames.length, 9);
    expect(durations.reduce((a, b) => a + b, 0)).toBeCloseTo(cycle, 9);
  });

  it("keeps one stride per cycle whatever the frame count: the split changes, not the cycle", () => {
    // The example authors two frames; a real bundle may author any number. The
    // cycle is stride/speed either way, so a third frame makes each frame shorter
    // rather than making the body cover one and a half strides.
    expect(walkCycleMs(3)).toBeCloseTo(walkCycleMs(2), 9);
    const three = frameDurationsMs("walk", [...walkFrames, walkFrames[0]!]);
    expect(three).toHaveLength(3);
    expect(three.reduce((a, b) => a + b, 0)).toBeCloseTo(walkCycleMs(3), 9);
  });

  it("replaces the authored durations for `walk` only", () => {
    // D7: nothing about typing or reading is tied to distance, so scaling them
    // would throw away the artist's timing for no gain.
    const idleEast = bundle.characters.pam!.animations.idle!.directions.east!;
    expect(idleEast.frames.map((f) => f.durationMs)).toEqual([150, 150]);
    expect(frameDurationsMs("idle", idleEast.frames)).toEqual([150, 150]);
    expect(frameDurationsMs("typing", idleEast.frames)).toEqual([150, 150]);
  });

  it("does not read the authored walk durations at all", () => {
    // The example authors 100/100. Feeding `walk` frames with absurd durations
    // must change nothing, which a build that honours durationMs cannot do.
    expect(walkFrames.map((f) => f.durationMs)).toEqual([100, 100]);
    const absurd = walkFrames.map((f) => ({ ...f, durationMs: 9_999 }));
    expect(frameDurationsMs("walk", absurd)).toEqual(frameDurationsMs("walk", walkFrames));
  });

  it("returns an empty cadence for an animation with no frames", () => {
    expect(frameDurationsMs("walk", [])).toEqual([]);
    expect(frameDurationsMs("idle", [])).toEqual([]);
  });
});
