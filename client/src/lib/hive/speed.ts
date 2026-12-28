/** Discrete simulation speed steps (live motion + replay). */
export const HIVE_SPEED_MULTIPLIERS = [0.5, 1, 2, 4] as const;

export type HiveSpeedMultiplier = (typeof HIVE_SPEED_MULTIPLIERS)[number];

export const DEFAULT_HIVE_SPEED_MULTIPLIER: HiveSpeedMultiplier = 1;

export const HIVE_AGENT_MOTION_MS = 850;
export const HIVE_FLYER_MOTION_MS = 1050;
export const HIVE_FLYER_FADE_MS = 1200;

export function isHiveSpeedMultiplier(value: number): value is HiveSpeedMultiplier {
  return (HIVE_SPEED_MULTIPLIERS as readonly number[]).includes(value);
}

export function hiveSpeedIndexFor(multiplier: number): number {
  const idx = HIVE_SPEED_MULTIPLIERS.indexOf(multiplier as HiveSpeedMultiplier);
  return idx >= 0 ? idx : HIVE_SPEED_MULTIPLIERS.indexOf(DEFAULT_HIVE_SPEED_MULTIPLIER);
}

export function clampHiveSpeedIndex(index: number): number {
  return Math.max(0, Math.min(HIVE_SPEED_MULTIPLIERS.length - 1, index));
}

export function hiveSpeedLabel(multiplier: HiveSpeedMultiplier): string {
  return multiplier === 1 ? "1×" : `${multiplier}×`;
}

export function hiveScaledMs(baseMs: number, multiplier: HiveSpeedMultiplier): number {
  return Math.max(80, Math.round(baseMs / multiplier));
}

export function hiveReplayFrameMs(multiplier: HiveSpeedMultiplier): number {
  return hiveScaledMs(900, multiplier);
}

/**
 * The one walking speed, in tiles per scene second (criterion 9, spec R3).
 *
 * `lg-hive-office-2783`. The floor's motion hook and the dormant pose module each
 * exported their own constant for this, both 4.5 — two answers to one question. They
 * collapse here and every reader migrated in the same change, with no shim and no
 * re-export alias. The dead names are deliberately not written down: a reader who
 * greps for one should find nothing rather than a comment pointing at a ghost.
 */
export const HIVE_WALK_TILES_PER_S = 4.5;

/** Leaving is brisker than arriving, so an ending run reads as leaving. Derived, not declared. */
export const HIVE_WALK_OUT_TILES_PER_S = HIVE_WALK_TILES_PER_S * 1.5;

/**
 * How far the body travels in one full walk cycle, in tiles (spec R5).
 *
 * Declared rather than read: no field of `sprite_bundle.v1` carries stride
 * displacement, so the cadence that keeps the feet from sliding has to be told how
 * far a cycle covers. It lives beside the speed because the two are one decision.
 *
 * One tile. A cycle is both feet, so the body covers one tile per two frames of the
 * contract example's `walk`, which at `HIVE_WALK_TILES_PER_S` is a 222 ms cycle —
 * 111 ms a frame against the 100 ms the example's artist authored. Declared, not
 * derived from that art: spec R5 forbids reading a stride out of frame durations,
 * because the bundle's durations do not know the office's pace and cannot change
 * with it. Changing this number changes the gait, not the speed.
 */
export const HIVE_WALK_STRIDE_TILES = 1;
