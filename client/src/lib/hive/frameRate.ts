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
 *
 * `lg-hive-office-2783`, spec R6 / design D6 amends that last paragraph rather
 * than contradicting it. A body at its desk can now STEP sprite frames while
 * standing perfectly still, so "nothing moves" is no longer the same question as
 * "nothing to recompute" and `anyMoving` alone would leave a working body's desk
 * pose frozen. `anyStepping` is the second half, and it is narrow on purpose:
 * a stepping state (walking or working, D5) **and** more than one resolved frame.
 *
 * The more-than-one-frame half is what keeps the park. Priced on the live
 * database, at least one run is live for 187.66 of 359.95 wall-clock hours —
 * 52.1% of wall clock — against a loop duty cycle of ~1.7% today, so waking for
 * every live run would be a ~30x increase on a surface the operator keeps open
 * all day. In the contract example `typing` is missing and falls back to a
 * single-frame `idle`, so an unguarded loop would spend that 52.1% at 15 fps
 * with nothing on screen changing. A loop with no changing frame is in progress
 * by nobody's reading, which is the reading `motion_v1.md` asks for.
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
  /**
   * At least one body is in a STEPPING state (walking or working, D5) **and** its
   * resolved animation has MORE THAN ONE frame (lg-hive-office-2783, spec R6 / D6).
   *
   * Narrow on purpose: a body at its desk can now be stepping sprite frames while
   * standing perfectly still, so `anyMoving` no longer answers 'is there anything to
   * recompute'. The more-than-one-frame half is the guard — in the contract example
   * `typing` is missing and falls back to a single-frame `idle`, so an unguarded
   * loop would spin at 15 fps with nothing on screen changing.
   */
  anyStepping: boolean;
}

export function selectFrameRate({
  interacting,
  anyMoving,
  anyStepping,
  reducedMotion,
}: FrameRateInputs): HiveFrameRate {
  if (reducedMotion) return 0;
  if (interacting) return 60;
  // ORed, not ANDed: a working body steps its desk pose while `anyMoving` is false,
  // and a walking body moves while nothing it draws has a second frame.
  if (anyMoving || anyStepping) return 15;
  return 0;
}
