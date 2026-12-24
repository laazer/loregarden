/**
 * One act's choreography as timed beats: a pure function from an act to its timestamped moments.
 *
 * Nothing here reads a clock. `beats()` works entirely in the act's own LOG-DERIVED ms base —
 * the base `absoluteLogTimes` produces, which is also the base of `ToolAct.firstAtMs`,
 * `ToolAct.lastAtMs` and `ToolAct.resultAtMs`. A renderer never compares a beat's `at` with
 * `clock.now()`: a log line carries `HH:MM:SS` with no date and a run with no `started_at`
 * anchors at the epoch, so the two bases can differ by decades. It anchors instead, at
 * `clock.firstSeen("actbeat|" + act.id, sceneNow)` (spec R1).
 *
 * STUB — the contract and the frame constants are settled (design D1-D9, spec R3/R5); the two
 * functions are the implement stage's work (lg-hive-office-2872). The tests in
 * `__tests__/actBeats.test.ts` are the definition.
 */

// kept-for: lg-hive-office-2872 - the beat contract the test-design stage pinned; HiveRunsMap
// wires it in at the implement stage, where usePulses stops measuring with its own setTimeout.
import { ACT_DWELL_MS, type ToolAct, type ToolActsModel } from "./toolActs";

/** How long one pulse takes to cross a spoke. The single source of the CSS keyframe's 0.9s. */
export const FLIGHT_MS = 900;
/**
 * The work phase, which is the model's own unshown-failure dwell. Imported rather than
 * re-declared so the picture's work phase and the model's dwell cannot drift apart (D3).
 */
export const WORK_MS = ACT_DWELL_MS;
/** How long a failed act's landed tint is held. */
export const REACT_MS = 200;

export type BeatName = "walk-in" | "arrive" | "work" | "result" | "react" | "leave";

export interface Beat {
  beat: BeatName;
  at: number;
}

export interface BeatBounds {
  /** Drop every beat later than this instant, or null to keep the whole list. */
  truncateAtMs: number | null;
}

/** The act a surface draws, with the beats it draws it from. */
export interface ShownBeats {
  act: ToolAct;
  beats: Beat[];
}

/**
 * One act's beats, oldest first, in the act's own log-derived ms base.
 *
 * See spec R3's definition table: walk-in at `firstAtMs`; arrive and work together one
 * `FLIGHT_MS` later; result at `max(arrive + WORK_MS, resultAtMs)` and only once `resultAtMs`
 * exists; react at the same instant and only for a failed act; leave after the reaction.
 */
export function beats(_act: ToolAct, _bounds: BeatBounds): Beat[] {
  throw new Error("actBeats.beats is not implemented yet (lg-hive-office-2872)");
}

/**
 * The beats of `model.shown` alone, truncated at the first newer act, or null when the run is
 * not active. Preserves toolActs R3-R5: only ever one act, and nothing queues.
 */
export function shownBeats(_model: ToolActsModel): ShownBeats | null {
  throw new Error("actBeats.shownBeats is not implemented yet (lg-hive-office-2872)");
}
