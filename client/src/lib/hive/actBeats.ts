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
 * The definition table is spec R3's; `__tests__/actBeats.test.ts` is its executable form.
 */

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
export function beats(act: ToolAct, bounds: BeatBounds): Beat[] {
  const arriveAt = act.firstAtMs + FLIGHT_MS;
  const list: Beat[] = [
    { beat: "walk-in", at: act.firstAtMs },
    { beat: "arrive", at: arriveAt },
    { beat: "work", at: arriveAt },
  ];
  if (act.resultAtMs !== null) {
    // The max() is what makes R4 true by construction: the stamp can be no earlier than the
    // result it stamps, however fast the call came back. A min() here, or the floor alone,
    // would land the stamp before the result existed.
    const resultAt = Math.max(arriveAt + WORK_MS, act.resultAtMs);
    list.push({ beat: "result", at: resultAt });
    // Only a failure reacts: on the measured 2.9% failure share a success reaction would read
    // as decoration (design D2).
    if (act.state === "failed") list.push({ beat: "react", at: resultAt });
    list.push({ beat: "leave", at: act.state === "failed" ? resultAt + REACT_MS : resultAt });
  }

  const bound = bounds.truncateAtMs;
  if (bound === null) return list;
  // A suffix is dropped, never a beat reordered or interpolated: a beat landing exactly on the
  // bound is kept, because the bound is the instant the next act begins (D4).
  const cut = list.findIndex((beat) => beat.at > bound);
  return cut === -1 ? list : list.slice(0, cut);
}

/**
 * The beats of `model.shown` alone, truncated at the first newer act, or null when the run is
 * not active. Preserves toolActs R3-R5: only ever one act, and nothing queues.
 *
 * The bound is the NEXT act's own `firstAtMs`, never anything derived from `lagMs`: during
 * R3's dwell the shown act is an older unshown failure, and the moment the newer act starts is
 * the moment the older one's remaining beats stop being true.
 */
export function shownBeats(model: ToolActsModel): ShownBeats | null {
  const shown = model.shown;
  // R4: the run's own status wins with no dwell, so leaving the active statuses drops the
  // remaining beats outright — no fade, no held frame.
  if (shown === null || model.phase !== "active") return null;
  const index = model.acts.findIndex((candidate) => candidate.id === shown.id);
  const newer = index === -1 ? undefined : model.acts[index + 1];
  return { act: shown, beats: beats(shown, { truncateAtMs: newer === undefined ? null : newer.firstAtMs }) };
}
