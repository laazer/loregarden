/**
 * One tiered clock for the whole floor, decided by a pure function.
 *
 * `lg-hive-workplace-900`, R25. `HiveCssAgent` used to open one uncapped
 * `requestAnimationFrame` loop *per body* and reposition it every frame even
 * standing still — twelve loops repainting a static office. The rate is a
 * decision, so it is a function, and the function takes every input as a
 * parameter: no clock, no DOM, no refs.
 *
 * The third tier parks at 0 rather than idling at clalt's ~2 fps
 * (clalt, MIT, @12c980c9514a, docs/office.md 'Battery'): `motion_v1.md` forbids
 * an ambient loop, and a DOM/CSS floor has nothing to recompute when nothing
 * moves. clalt's 2 fps keeps a 3D camera re-drawing, which this renderer has
 * none of.
 */

/** The three declared tiers, in frames per second. `0` means no loop at all. */
export type HiveFrameRate = 60 | 15 | 0;

export interface FrameRateInputs {
  /** The operator is touching the floor right now (a pointer is down on it). */
  interacting: boolean;
  /** At least one body is walking in or out. */
  anyMoving: boolean;
  /** The reader asked the OS for less motion. Wins over everything. */
  reducedMotion: boolean;
}

export function selectFrameRate({
  interacting,
  anyMoving,
  reducedMotion,
}: FrameRateInputs): HiveFrameRate {
  if (reducedMotion) return 0;
  if (interacting) return 60;
  if (anyMoving) return 15;
  return 0;
}
