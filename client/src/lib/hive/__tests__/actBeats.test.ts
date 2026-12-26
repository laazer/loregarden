/**
 * `beats(act, bounds)` and `shownBeats(model)` — spec R3 (the definition table) and R5
 * (truncation preserves toolActs R3-R5), lg-hive-office-2872.
 *
 * The contract these tests hold `client/src/lib/hive/actBeats.ts` to, in the act's own
 * log-derived ms base and with no clock anywhere in it:
 *
 *   walk-in  at f                                     (f = act.firstAtMs)
 *   arrive   at f + FLIGHT_MS                         — one instant with `work`
 *   work     at f + FLIGHT_MS
 *   result   at max(f + FLIGHT_MS + WORK_MS, r)       only when r !== null (r = act.resultAtMs)
 *   react    at the same instant as `result`          only when r !== null and state 'failed'
 *   leave    at react.at + REACT_MS, else result.at
 *
 * The `max()` in `result` is what makes R4's property true by construction, so every mutation
 * that would remove it has a case here: a result inside the floor (AC1) and one far beyond it
 * (AC2). The property test over the generated space lives in `actBeatsProperty.test.ts`.
 */

import fs from "node:fs";
import path from "node:path";

import {
  FLIGHT_MS,
  REACT_MS,
  WORK_MS,
  beats,
  shownBeats,
  type Beat,
  type BeatBounds,
} from "../actBeats";
import { ACT_DWELL_MS, buildToolActs, type ToolAct, type ToolActRunInput, type ToolActsModel } from "../toolActs";
import type { LogLine } from "../../../api/runLogTypes";

const WHOLE: BeatBounds = { truncateAtMs: null };

const SOURCE = fs.readFileSync(path.resolve(__dirname, "../actBeats.ts"), "utf8");
/** The module with its comments removed: a rule about the code must not be met by its prose. */
const CODE = SOURCE.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/[^\n]*/g, "");

function act(overrides: Partial<ToolAct> = {}): ToolAct {
  return {
    id: "act|a",
    runId: "r1",
    agentId: "backend_implementer",
    place: "files",
    tool: "Read",
    label: "f.ts",
    state: "done",
    callsInLog: 1,
    time: "10:00:00",
    firstAtMs: 1000,
    lastAtMs: 1000,
    resultAtMs: 1200,
    ...overrides,
  };
}

function model(overrides: Partial<ToolActsModel> = {}): ToolActsModel {
  const only = act();
  return {
    runId: "r1",
    agentId: "backend_implementer",
    acts: [only],
    shown: only,
    lagMs: 0,
    failuresSkipped: 0,
    activity: "calls",
    phase: "active",
    ...overrides,
  };
}

const names = (list: readonly Beat[]) => list.map((b) => b.beat);

describe("frame constants (R3, D3)", () => {
  it("names the pulse's 900 ms once, and takes the work phase from the model's own dwell", () => {
    expect(FLIGHT_MS).toBe(900);
    expect(REACT_MS).toBe(200);
    // Break: re-declaring `WORK_MS = 600` passes every beat test here and silently lets the
    // picture's work phase drift from the model's unshown-failure dwell the first time one moves.
    expect(WORK_MS).toBe(ACT_DWELL_MS);
  });

  it("imports ACT_DWELL_MS rather than re-declaring its value (break: a copied 600)", () => {
    expect(SOURCE).toMatch(/import\s*\{[^}]*ACT_DWELL_MS/s);
    expect(CODE).toMatch(/WORK_MS\s*=\s*ACT_DWELL_MS/);
    // The literal the import exists to avoid. `600` must appear nowhere in the module's code.
    expect(CODE.replace(/WORK_MS\s*=\s*ACT_DWELL_MS/g, "")).not.toMatch(/\b600\b/);
  });
});

describe("beats() reads no clock (R3-AC4, R1-AC1)", () => {
  it("touches no clock, no Date, no window and no DOM", () => {
    // CODE, not SOURCE: the module's own prose names the clock seam it must not reach for.
    expect(CODE).not.toMatch(/\bDate\b/);
    expect(CODE).not.toMatch(/\bwindow\b/);
    expect(CODE).not.toMatch(/\bdocument\b/);
    expect(CODE).not.toMatch(/\bperformance\b/);
    expect(CODE).not.toMatch(/HiveClock|sceneTime|wallClock|useHiveClock/);
  });

  it("imports only from the act model (break: a convenience import of the clock seam)", () => {
    const imports = [...CODE.matchAll(/from\s+"([^"]+)"/g)].map((m) => m[1]);
    expect(imports).toEqual(["./toolActs"]);
  });

  it("returns deep-equal lists for the same arguments, in a fresh array each call (A3)", () => {
    const one = beats(act(), WHOLE);
    const two = beats(act(), WHOLE);
    expect(two).toEqual(one);
    // Break: memoising onto the act, or returning a module-level array, lets a caller that
    // truncates in place corrupt the next reader.
    expect(two).not.toBe(one);
  });
});

describe("the definition table (R3-AC1, R3-AC2, R3-AC3)", () => {
  it("floors a fast result at FLIGHT_MS + WORK_MS, and draws no reaction on a success", () => {
    // R3-AC1: f 1000, r 1200 ('done'). The real result beat the floor, so the floor wins.
    expect(beats(act({ state: "done", firstAtMs: 1000, resultAtMs: 1200 }), WHOLE)).toEqual([
      { beat: "walk-in", at: 1000 },
      { beat: "arrive", at: 1900 },
      { beat: "work", at: 1900 },
      { beat: "result", at: 2500 },
      { beat: "leave", at: 2500 },
    ]);
  });

  it("lets a late result beat the floor, and holds a failed act's reaction for REACT_MS", () => {
    // R3-AC2: f 1000, r 9000 ('failed'). Break: min() instead of max() puts result at 2500.
    expect(beats(act({ state: "failed", firstAtMs: 1000, resultAtMs: 9000 }), WHOLE)).toEqual([
      { beat: "walk-in", at: 1000 },
      { beat: "arrive", at: 1900 },
      { beat: "work", at: 1900 },
      { beat: "result", at: 9000 },
      { beat: "react", at: 9000 },
      { beat: "leave", at: 9200 },
    ]);
  });

  it("ends at `work` while no result line has closed the call, for 'running' and for 'unknown'", () => {
    // R3-AC3. "No result means no end": not a result at the floor, not a leave, not a react.
    for (const state of ["running", "unknown"] as const) {
      expect(beats(act({ state, firstAtMs: 4000, resultAtMs: null }), WHOLE)).toEqual([
        { beat: "walk-in", at: 4000 },
        { beat: "arrive", at: 4900 },
        { beat: "work", at: 4900 },
      ]);
    }
  });

  it("gives a failed act with no result line no reaction either (break: react keyed on state alone)", () => {
    expect(names(beats(act({ state: "failed", resultAtMs: null }), WHOLE))).toEqual(["walk-in", "arrive", "work"]);
  });

  it("puts a result exactly at the floor at the floor, with leave on the same instant", () => {
    // Boundary: r === f + FLIGHT_MS + WORK_MS. max() and min() agree here, which is why it
    // cannot be the only case; it is here to pin the off-by-one on the floor itself.
    const list = beats(act({ state: "done", firstAtMs: 0, resultAtMs: FLIGHT_MS + WORK_MS }), WHOLE);
    expect(list).toEqual([
      { beat: "walk-in", at: 0 },
      { beat: "arrive", at: 900 },
      { beat: "work", at: 900 },
      { beat: "result", at: 1500 },
      { beat: "leave", at: 1500 },
    ]);
  });

  it("keeps a result that landed before its own call's flight even started at the floor", () => {
    // r === f: a call whose result line shares the call's second (the log's clock is accurate
    // to the second, with 40 of one run's calls inside one of them).
    const list = beats(act({ state: "done", firstAtMs: 7000, resultAtMs: 7000 }), WHOLE);
    expect(list.find((b) => b.beat === "result")).toEqual({ beat: "result", at: 8500 });
  });

  it("works in the epoch-anchored base a run with no started_at produces", () => {
    // Break: an implementation that treated `at` as wall time and clamped to "now" would
    // collapse this act, whose base is 1970.
    const list = beats(act({ state: "failed", firstAtMs: 36_000_000, resultAtMs: 36_050_000 }), WHOLE);
    expect(list.map((b) => b.at)).toEqual([36_000_000, 36_000_900, 36_000_900, 36_050_000, 36_050_000, 36_050_200]);
  });
});

describe("truncation (R3, D4)", () => {
  const failed = act({ state: "failed", firstAtMs: 1000, resultAtMs: 9000 });
  const full = [1000, 1900, 1900, 9000, 9000, 9200];

  it("drops the trailing beats only, never reorders and never interpolates", () => {
    const list = beats(failed, { truncateAtMs: 5000 });
    expect(list).toEqual([
      { beat: "walk-in", at: 1000 },
      { beat: "arrive", at: 1900 },
      { beat: "work", at: 1900 },
    ]);
  });

  it("keeps a beat landing exactly on the bound (break: >= instead of >)", () => {
    expect(names(beats(failed, { truncateAtMs: 1900 }))).toEqual(["walk-in", "arrive", "work"]);
    expect(names(beats(failed, { truncateAtMs: 9000 }))).toEqual(["walk-in", "arrive", "work", "result", "react"]);
    expect(names(beats(failed, { truncateAtMs: 9200 }))).toEqual(names(beats(failed, WHOLE)));
  });

  it("returns an empty list when the bound is before the first beat", () => {
    expect(beats(failed, { truncateAtMs: 999 })).toEqual([]);
  });

  it("keeps the whole list when the bound is after the last beat", () => {
    expect(beats(failed, { truncateAtMs: 1_000_000 }).map((b) => b.at)).toEqual(full);
  });
});

describe("shownBeats (R5-AC1, R5-AC2, R5-AC3)", () => {
  const older = act({ id: "act|old", state: "failed", firstAtMs: 1000, lastAtMs: 1000, resultAtMs: 1400 });
  const newer = act({ id: "act|new", state: "running", firstAtMs: 2200, lastAtMs: 2200, resultAtMs: null });

  it("gives beats to model.shown alone, and nothing to any other act (R5-AC1, toolActs R3)", () => {
    const result = shownBeats(model({ acts: [older, newer], shown: newer }));
    expect(result?.act.id).toBe("act|new");
    // Break: flat-mapping every act would queue a second journey the agent never made.
    expect(result?.beats.map((b) => b.at)).toEqual([2200, 3100, 3100]);
  });

  it("truncates an older shown act at the first NEWER act's firstAtMs (R5-AC2, the R3 dwell)", () => {
    // R3's failure pre-emption makes `shown` older than the newest act for one ACT_DWELL_MS, so
    // truncateAtMs is not dead code. The failure's own beats run 1000 / 1900 / 1900 / 2500 /
    // 2500 / 2700, and the newer act starts at 2200: the trailing three are cut.
    const result = shownBeats(model({ acts: [older, newer], shown: older, lagMs: ACT_DWELL_MS }));
    expect(result?.act.id).toBe("act|old");
    expect(result?.beats).toEqual([
      { beat: "walk-in", at: 1000 },
      { beat: "arrive", at: 1900 },
      { beat: "work", at: 1900 },
    ]);
  });

  it("does not derive the bound from lagMs (break: truncateAtMs = shown.firstAtMs + lagMs)", () => {
    // lagMs is 0 or ACT_DWELL_MS and says nothing about where the newer act starts. Here the
    // newer act starts 5000 ms after the shown one, so a lag-derived bound would cut at 1600
    // and lose `arrive` — a pulse that never reaches its station.
    const far = act({ id: "act|far", state: "running", firstAtMs: 6000, lastAtMs: 6000, resultAtMs: null });
    const result = shownBeats(model({ acts: [older, far], shown: older, lagMs: ACT_DWELL_MS }));
    expect(names(result?.beats ?? [])).toEqual(["walk-in", "arrive", "work", "result", "react", "leave"]);
    expect(result?.beats.at(-1)).toEqual({ beat: "leave", at: 2700 });
  });

  it("leaves the newest shown act untruncated", () => {
    const result = shownBeats(model({ acts: [older, newer], shown: newer }));
    expect(result?.beats).toEqual(beats(newer, WHOLE));
  });

  it("returns null for a run that has left the active statuses, with no dwell (R5-AC3, R4)", () => {
    for (const phase of ["waiting", "ended"] as const) {
      expect(shownBeats(model({ acts: [older, newer], shown: newer, phase }))).toBeNull();
    }
  });

  it("returns null when the run shows no act at all", () => {
    expect(shownBeats(model({ acts: [], shown: null }))).toBeNull();
  });

  it("ignores an act OLDER than shown when choosing the bound (break: 'any other act')", () => {
    // Three acts, shown in the middle: the bound is the first act newer than shown, not the
    // first act that is not shown. An implementation that took acts[0] would cut everything.
    const middle = act({ id: "act|mid", state: "failed", firstAtMs: 3000, lastAtMs: 3000, resultAtMs: 3100 });
    const last = act({ id: "act|last", state: "running", firstAtMs: 4600, lastAtMs: 4600, resultAtMs: null });
    const first = act({ id: "act|first", state: "done", firstAtMs: 1000, lastAtMs: 1000, resultAtMs: 1100 });
    const result = shownBeats(model({ acts: [first, middle, last], shown: middle, lagMs: ACT_DWELL_MS }));
    expect(names(result?.beats ?? [])).toEqual(["walk-in", "arrive", "work", "result", "react"]);
    expect(result?.beats.at(-1)).toEqual({ beat: "react", at: 4500 });
  });
});

describe("shownBeats over the real act model (R5, R9)", () => {
  const tool = (text: string, time: string): LogLine => ({ tag: "TOOL", text, time });

  function run(lines: LogLine[], overrides: Partial<ToolActRunInput> = {}): ToolActRunInput {
    return {
      runId: "r1",
      runCode: "run_a",
      agentId: "backend_implementer",
      stageKey: "implement",
      status: "running",
      adapter: "claude",
      callLinesExpected: true,
      startedAt: "2026-11-20T10:00:00Z",
      lines,
      ...overrides,
    };
  }

  // A real dwell: a failure at Files that has not been shown, then a newer call at Shell.
  const lines = [
    tool("call · Read · a.ts", "10:00:01"),
    tool("result · failed\nboom", "10:00:02"),
    tool("call · Bash · npm test", "10:00:02"),
  ];

  it("hands the pre-empting failure's beats out, cut at the newer act's own start", () => {
    const built = buildToolActs(run(lines), 0, null);
    expect(built.shown?.state).toBe("failed");
    expect(built.lagMs).toBe(ACT_DWELL_MS);
    const result = shownBeats(built);
    const newest = built.acts[built.acts.length - 1];
    expect(result?.act.id).toBe(built.shown?.id);
    expect(result?.beats.every((b) => b.at <= newest.firstAtMs)).toBe(true);
    // Non-vacuous: the untruncated list reaches past the newer act's start, so something was cut.
    expect(beats(built.shown!, WHOLE).length).toBeGreaterThan(result!.beats.length);
  });

  it("adds no lag of its own: ACT_LAG_BUDGET_MS still bounds the model (R9-AC2)", () => {
    const built = buildToolActs(run(lines), 0, null);
    expect(built.lagMs).toBeLessThanOrEqual(2000);
    const before = buildToolActs(run(lines), 0, null).lagMs;
    shownBeats(built);
    expect(buildToolActs(run(lines), 0, null).lagMs).toBe(before);
  });
});
