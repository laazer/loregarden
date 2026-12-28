/**
 * One pure module owns the whole animation decision: a body's motion and path
 * delta become a bundle animation name, a resolved direction, and the frame to
 * draw at a given scene-ms.
 *
 * `lg-hive-office-2783`. Spec R1 (facing), R2 (the typed table), R4 (the frame is a
 * pure function of scene time) and R5/D7 (the cadence comes from the one
 * walk-speed value, not the bundle's authored `durationMs`).
 *
 * Frames step here rather than in CSS keyframes: `index.css:116-127` forces
 * `animation-iteration-count: 1 !important` under `prefers-reduced-motion`, so a
 * `steps()` walk cycle would settle on its LAST frame rather than a standing pose,
 * and a CSS animation keeps advancing while the tab is hidden, where `rAF` stops
 * and `HiveClock.tsx:60-67` already re-rates scene time to 0.
 */

import { HIVE_WALK_STRIDE_TILES, HIVE_WALK_TILES_PER_S } from "./speed";
import { bundleCharacterFor } from "./spriteBundle";
import { resolveAnimation, type ResolvedAnimation } from "./spriteBundle/fallback";
import type {
  HiveDirection,
  SpriteBundle,
  SpriteFrame,
  SpritePoint,
} from "./spriteBundle/types";
import type { HiveAgentMotion } from "./worldModel";

/** What one motion is drawn as, and whether its frames advance (D5). */
export interface BodyAnimationEntry {
  /** The bundle animation asked for. A substitution is the bundle's business, not this table's. */
  animation: string;
  /** D5: only `walking` and `working` step; the other four hold frame 0 of their own pose. */
  steps: boolean;
}

/**
 * Every member of `HiveAgentMotion` to a bundle animation — no default arm and no
 * call site coalescing a missing motion to a standing pose, so a seventh member is a
 * compile error rather than a silent default (criterion 2).
 *
 * The criterion's five words reach this table through the world model's own
 * collapse: `motionForBody` (worldModel.ts:170-184) already folds `blocked` and
 * `awaiting` into `waiting` and `done` into `success`. `ghost` is named by no
 * criterion word and still gets an entry, because unmapped means unmapped.
 *
 * Which entries step is D5's answer and lives in this column rather than in a second
 * table: `working` is the only desk state whose motion carries something a still
 * frame cannot — is this run alive or stuck — and `waiting` and `blocked` are
 * DEFINED by the absence of motion, which is the contrast that makes a full floor
 * readable at a glance.
 */
export const BODY_ANIMATION: Record<HiveAgentMotion, BodyAnimationEntry> = {
  idle: { animation: "idle", steps: false },
  walking: { animation: "walk", steps: true },
  working: { animation: "typing", steps: true },
  waiting: { animation: "reading", steps: false },
  success: { animation: "idle", steps: false },
  // Keeps the existing `.hive-css--stale` opacity/saturate treatment; the pose is
  // only the half of `ghost` the bundle draws.
  ghost: { animation: "idle", steps: false },
};

/**
 * The motion a body is DRAWN in. A walking body overrides its status pose with
 * `walk` (spec R2): where it is going is the thing a moving body tells you, and its
 * status is already in words beside it.
 *
 * One function rather than the same conditional at the hook and at the component,
 * which would be two answers to one question the moment either moved.
 */
export function drawnMotionFor(motion: HiveAgentMotion, walking: boolean): HiveAgentMotion {
  return walking ? "walking" : motion;
}

/**
 * Where a body faces before it has ever walked. `fallback.ts:69` resolves a
 * standing pose in `south`, so any other initial facing would ask the bundle for a
 * direction it substitutes, which reads as a missing animation rather than a pose.
 */
export const HIVE_INITIAL_FACING: HiveDirection = "south";

/**
 * The direction a path delta faces (spec R1): the dominant axis, `null` for a zero
 * delta so the caller can hold what it had. Screen axes, so a smaller `y` is north.
 *
 * `null` rather than a default is the whole of criterion 1: a body that walked east
 * stands facing east, and the hold lives at the one call site in `useFloorMotion`.
 *
 * The tie rule, declared: a perfect diagonal reads as east or west. `findPathTiles`
 * emits 4-connected tiles so no caller is expected to hand one over, but a total
 * function cannot be accidentally axis-ordered — the sideways pair is chosen because
 * east and west are the pair every bundle can draw, east/west being mirrors.
 */
export function facingFor(from: SpritePoint, to: SpritePoint): HiveDirection | null {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  if (dx === 0 && dy === 0) return null;
  if (Math.abs(dx) >= Math.abs(dy)) return dx > 0 ? "east" : "west";
  return dy > 0 ? "south" : "north";
}

/**
 * The frame index at `elapsedMs` into an animation whose frames last `durations`
 * (spec R4). Pure: the same scene time gives the same frame, which is what makes a
 * hidden tab and a data refetch both free (criteria 4 and 7).
 *
 * A boundary belongs to the LATER frame. An empty or zero-length cadence is frame 0
 * rather than `-1` or `NaN`: either of those reaches the crop and writes a
 * `backgroundPosition` the browser ignores, so the body draws its top-left corner
 * forever with nothing reporting it.
 */
export function frameAt(
  durations: readonly number[],
  elapsedMs: number,
  loop: boolean,
): number {
  if (durations.length === 0) return 0;
  const total = durations.reduce((sum, d) => sum + d, 0);
  if (!(total > 0)) return 0;
  if (elapsedMs <= 0) return 0;
  if (!loop && elapsedMs >= total) return durations.length - 1;
  // A modulus, not a subtraction per call: the latter is right for the first wrap
  // and drifts after it.
  let remaining = loop ? elapsedMs % total : elapsedMs;
  for (let index = 0; index < durations.length; index += 1) {
    remaining -= durations[index]!;
    if (remaining < 0) return index;
  }
  return durations.length - 1;
}

/**
 * One full walk cycle in ms: `HIVE_WALK_STRIDE_TILES / tilesPerSecond`, so the foot
 * anchor advances exactly one stride per cycle at any speed (criterion 3, R5/D7).
 *
 * `_frameCount` is not read. The cycle is a distance over a speed, so a bundle that
 * authors a third frame makes each frame shorter rather than making the body cover
 * one and a half strides; the parameter stays because the caller that splits the
 * cycle has it to hand and a reader expects the cycle to know its frames.
 */
export function walkCycleMs(
  _frameCount: number,
  tilesPerSecond: number = HIVE_WALK_TILES_PER_S,
): number {
  return (HIVE_WALK_STRIDE_TILES / tilesPerSecond) * 1000;
}

/**
 * The per-frame cadence an animation is drawn at. `walk` is re-timed from the one
 * walk-speed value and its authored `durationMs` is not read at all; every other
 * animation keeps the artist's timing, because nothing about typing or reading is
 * tied to distance (D7).
 *
 * The walk cycle is split EVENLY. Keeping the authored per-frame split while scaling
 * the cycle still advances one stride per cycle and still slides the feet inside it,
 * which is the half of criterion 3 a cycle-only assertion cannot see.
 */
export function frameDurationsMs(animation: string, frames: readonly SpriteFrame[]): number[] {
  if (frames.length === 0) return [];
  if (animation !== "walk") return frames.map((frame) => frame.durationMs);
  const each = walkCycleMs(frames.length) / frames.length;
  return frames.map(() => each);
}

/** What one body draws this instant, resolved once per state change rather than per frame. */
export interface BodyDraw {
  /** The animation `BODY_ANIMATION` asked the bundle for. */
  asked: string;
  /** What the bundle resolved to, which differs wherever it substituted. */
  drawn: string;
  /** What the bundle had to substitute to get there, or null where it drew what was asked. */
  substituted: ResolvedAnimation["substituted"];
  sheetUrl: string;
  frames: readonly SpriteFrame[];
  /** The cadence to draw at: re-timed from the one walk speed for `walk` only (D7). */
  durations: number[];
  loop: boolean;
  mirrored: boolean;
  footAnchor: SpritePoint;
  /** D5 and D6 together: a stepping state AND more than one resolved frame. */
  steps: boolean;
}

/**
 * What a body draws: its motion, its held facing, and whatever the bundle has for
 * the character it carries. `null` is the 'keeps its static sprite' branch, and it
 * is where every live body sits today — `bundleData.ts` ships no bundle and
 * `worldModel.ts` sets `character: null` on every one (spec R10).
 *
 * One function for two renderers. The floor's tiered loop writes the crop
 * imperatively at 15 fps and the dev case page renders a held frame declaratively;
 * they differ only in where the time comes from, so the resolution is shared rather
 * than answered twice.
 */
export function resolveBodyAnimation(
  bundle: SpriteBundle | undefined,
  character: string | null,
  motion: HiveAgentMotion,
  facing: HiveDirection,
): BodyDraw | null {
  if (!bundle || !character) return null;
  const sprites = bundleCharacterFor(character, bundle);
  if (!sprites) return null;
  const entry = BODY_ANIMATION[motion];
  const resolved = resolveAnimation(sprites, entry.animation, facing);
  if (!resolved) return null;
  const { frames } = resolved.direction;
  const durations = frameDurationsMs(resolved.animation, frames);
  return {
    asked: entry.animation,
    drawn: resolved.animation,
    substituted: resolved.substituted,
    sheetUrl: resolved.direction.sheetUrl,
    frames,
    durations,
    loop: sprites.animations[resolved.animation]?.loop ?? false,
    mirrored: resolved.direction.mirrored,
    footAnchor: sprites.footAnchor,
    // D6's guard: a single resolved frame schedules nothing, so the loop parks
    // exactly as it does today rather than spinning with nothing changing.
    steps: entry.steps && durations.length > 1,
  };
}

/** Whether two resolutions draw the same thing; `frames` is stable per parsed bundle. */
export function sameBodyDraw(a: BodyDraw | null, b: BodyDraw | null): boolean {
  if (a === null || b === null) return a === b;
  return (
    a.asked === b.asked &&
    a.drawn === b.drawn &&
    a.sheetUrl === b.sheetUrl &&
    a.mirrored === b.mirrored &&
    a.frames === b.frames
  );
}
