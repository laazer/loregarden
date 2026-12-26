/**
 * The property R4 states: no `result`, `react` or `leave` beat is ever earlier than the call's
 * own result time, and a beat list never goes backwards. lg-hive-office-2872, AC2.
 *
 * Over a SEEDED, hand-rolled generator — the client carries no fast-check and no jsverify, and
 * adding one is out of scope (A4). The seed is what makes a failure reproducible; there is no
 * shrinking. `Math.random` is never called, so two runs of this file generate the same corpus.
 *
 * The generator's case distribution is part of the criterion, not advice (spec R4): a generator
 * that only ever put `resultAtMs` inside the FLIGHT_MS + WORK_MS floor would make P2 vacuous —
 * every result beat would sit at the floor and the `max()` the property exists to protect would
 * never be exercised. `covers the space the property needs` below fails if that happens, and it
 * reads the buckets off the generated corpus rather than trusting the generator's own prose.
 */

import { FLIGHT_MS, REACT_MS, WORK_MS, beats, type Beat, type BeatBounds } from "../actBeats";
import type { MapPlaceId } from "../agentMap";
import type { ToolAct, ToolActState } from "../toolActs";

/** The seed. A failure here is reproduced by running this file again, not by luck. */
const SEED = 0x2872;
/** Generated cases. The criterion's floor is 200. */
const CASES = 240;

/** A run's log anchored on a real `started_at`: `absoluteLogTimes` floors it to that midnight. */
const STARTED_AT_BASE = 1_795_478_400_000;
const DAY_MS = 86_400_000;
const FLOOR_MS = FLIGHT_MS + WORK_MS;

/** mulberry32: 32 bits of state, no dependency, identical output for an identical seed. */
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type ResultKind = "none" | "at-call" | "inside-floor" | "at-floor" | "far-beyond";

interface Case {
  act: ToolAct;
  bounds: BeatBounds;
  /** Which bucket the generator drew, kept so the corpus can be audited for coverage. */
  resultKind: ResultKind;
  boundKind: "none" | "before-first" | "inside" | "after-last";
  anchor: "epoch" | "started-at";
}

function generate(seed: number, count: number): Case[] {
  const rnd = mulberry32(seed);
  const pick = <T,>(xs: readonly T[]): T => xs[Math.floor(rnd() * xs.length)];
  const between = (lo: number, hi: number) => lo + Math.floor(rnd() * (hi - lo + 1));
  const out: Case[] = [];

  for (let i = 0; i < count; i += 1) {
    // A2's co-variance, honoured by construction: a done or failed call HAS a result line, a
    // running or unknown one has none. Generating a shape the real model cannot produce would
    // check the property against nothing.
    const state = pick<ToolActState>(["running", "done", "failed", "unknown"]);
    const hasResult = state === "done" || state === "failed";
    const anchor = pick<Case["anchor"]>(["epoch", "started-at"]);
    const base = anchor === "epoch" ? 0 : STARTED_AT_BASE;
    const firstAtMs = base + between(0, DAY_MS - 1);

    const resultKind: ResultKind = hasResult
      ? pick<ResultKind>(["at-call", "inside-floor", "at-floor", "far-beyond"])
      : "none";
    const resultAtMs =
      resultKind === "none"
        ? null
        : resultKind === "at-call"
          ? firstAtMs
          : resultKind === "inside-floor"
            ? firstAtMs + between(1, FLOOR_MS - 1)
            : resultKind === "at-floor"
              ? firstAtMs + FLOOR_MS
              : firstAtMs + between(FLOOR_MS + 1, 120_000);

    const callsInLog = pick([1, 1, between(2, 40)]);
    const lastAtMs = firstAtMs + (callsInLog > 1 ? between(0, 10_000) : 0);
    const act: ToolAct = {
      id: `act|gen-${i}`,
      runId: `r${i % 7}`,
      agentId: "backend_implementer",
      place: pick<MapPlaceId>(["files", "shell", "inbox", "memory", "desk"]),
      tool: "Read",
      label: `f${i}.ts`,
      state,
      callsInLog,
      time: "10:00:00",
      firstAtMs,
      lastAtMs,
      resultAtMs,
    };

    // The bound is derived from the act's own fields, never from `beats()` — a bound read off
    // the function under test could not catch that function putting a beat in the wrong place.
    const last = (resultAtMs === null ? firstAtMs + FLOOR_MS : Math.max(firstAtMs + FLOOR_MS, resultAtMs)) + REACT_MS;
    const boundKind = pick<Case["boundKind"]>(["none", "before-first", "inside", "after-last"]);
    const truncateAtMs =
      boundKind === "none"
        ? null
        : boundKind === "before-first"
          ? firstAtMs - between(1, 5_000)
          : boundKind === "inside"
            ? between(firstAtMs, last)
            : last + between(1, 5_000);

    out.push({ act, bounds: { truncateAtMs }, resultKind, boundKind, anchor });
  }
  return out;
}

const CORPUS = generate(SEED, CASES);
const ENDING_BEATS = new Set<Beat["beat"]>(["result", "react", "leave"]);

describe(`the beat property over ${CASES} seeded acts (seed 0x${SEED.toString(16)}) — AC2, R4`, () => {
  it("generates the same corpus twice (R4-AC2: a failure is reproducible, not lucky)", () => {
    expect(generate(SEED, CASES)).toEqual(generate(SEED, CASES));
    // Break: a generator keyed on Math.random, or on a seed derived from the clock.
    expect(generate(SEED + 1, CASES)).not.toEqual(CORPUS);
  });

  it("covers the space the property needs (break: a corpus that makes P2 vacuous)", () => {
    const count = (p: (c: Case) => boolean) => CORPUS.filter(p).length;
    for (const kind of ["none", "at-call", "inside-floor", "at-floor", "far-beyond"] as const) {
      expect({ kind, n: count((c) => c.resultKind === kind) > 0 }).toEqual({ kind, n: true });
    }
    for (const kind of ["none", "before-first", "inside", "after-last"] as const) {
      expect(count((c) => c.boundKind === kind)).toBeGreaterThan(0);
    }
    for (const state of ["running", "done", "failed", "unknown"] as const) {
      expect(count((c) => c.act.state === state)).toBeGreaterThan(0);
    }
    expect(count((c) => c.anchor === "epoch")).toBeGreaterThan(0);
    expect(count((c) => c.anchor === "started-at")).toBeGreaterThan(0);
    expect(count((c) => c.act.place === "desk")).toBeGreaterThan(0);
    expect(count((c) => c.act.callsInLog > 1)).toBeGreaterThan(0);
    // The cases the `max()` exists for: a real result later than the floor. Without these the
    // property holds for an implementation that ignores resultAtMs entirely.
    expect(count((c) => c.resultKind === "far-beyond")).toBeGreaterThanOrEqual(20);
    expect(CORPUS).toHaveLength(CASES);
    expect(CASES).toBeGreaterThanOrEqual(200);
  });

  it("P1-P4 hold for every generated act and bound", () => {
    for (const { act, bounds } of CORPUS) {
      const list = beats(act, bounds);
      const where = `${act.id} state=${act.state} f=${act.firstAtMs} r=${act.resultAtMs} bound=${bounds.truncateAtMs}`;

      // P1: never backwards.
      const ats = list.map((b) => b.at);
      expect({ where, ats }).toEqual({ where, ats: [...ats].sort((a, b) => a - b) });

      const ending = list.filter((b) => ENDING_BEATS.has(b.beat));
      if (act.resultAtMs === null) {
        // P3: no result line, no ending beats at all.
        expect({ where, ending: ending.map((b) => b.beat) }).toEqual({ where, ending: [] });
      } else {
        // P2: the stamp never lands before the result exists (lg-hive-office-2787's criterion).
        for (const beat of ending) {
          expect({ where, beat: beat.beat, at: beat.at >= act.resultAtMs }).toEqual({
            where,
            beat: beat.beat,
            at: true,
          });
        }
      }

      // P4: react iff a result exists and the act failed.
      const reacted = list.some((b) => b.beat === "react");
      const shouldReact =
        act.resultAtMs !== null &&
        act.state === "failed" &&
        // ...unless the bound cut the reaction off, which is the one way it legitimately absents.
        (bounds.truncateAtMs === null || bounds.truncateAtMs >= Math.max(act.firstAtMs + FLOOR_MS, act.resultAtMs));
      expect({ where, reacted }).toEqual({ where, reacted: shouldReact });
    }
  });

  it("a bound only ever removes a suffix: the truncated list is a prefix of the whole one", () => {
    for (const { act, bounds } of CORPUS) {
      if (bounds.truncateAtMs === null) continue;
      const whole = beats(act, { truncateAtMs: null });
      const cut = beats(act, bounds);
      expect(cut).toEqual(whole.slice(0, cut.length));
      // And the first dropped beat really was later than the bound (break: an off-by-one that
      // drops one beat too many, which no equality on the kept prefix would notice).
      if (cut.length < whole.length) {
        expect(whole[cut.length].at).toBeGreaterThan(bounds.truncateAtMs);
      }
      if (cut.length > 0) {
        expect(cut[cut.length - 1].at).toBeLessThanOrEqual(bounds.truncateAtMs);
      }
    }
  });

  it("puts the result beat at exactly max(floor, resultAtMs) — the invariant the max() is", () => {
    // P2 alone is satisfied by pushing every ending beat to +Infinity. This pins the value.
    let floorWon = 0;
    let resultWon = 0;
    for (const { act } of CORPUS) {
      if (act.resultAtMs === null) continue;
      const list = beats(act, { truncateAtMs: null });
      const result = list.find((b) => b.beat === "result");
      const expected = Math.max(act.firstAtMs + FLOOR_MS, act.resultAtMs);
      expect({ id: act.id, at: result?.at }).toEqual({ id: act.id, at: expected });
      if (expected === act.firstAtMs + FLOOR_MS) floorWon += 1;
      else resultWon += 1;
    }
    // Both arms of the max() were taken, so neither branch is unexercised.
    expect(floorWon).toBeGreaterThan(0);
    expect(resultWon).toBeGreaterThan(0);
  });
});
