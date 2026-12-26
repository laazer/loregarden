/**
 * The act renderer draws a pulse's PRESENCE from the beats, at the injected clock — AC5, AC8,
 * AC9 of lg-hive-office-2872 (spec R1-AC2, R6, R7, R8; design D2, D6, D7, D8).
 *
 * Every test here moves the CLOCK, never jest's timers. Advancing timers re-proves the timer
 * path and cannot tell a stranded pulse from a correct one — which is the whole defect
 * `window.setTimeout(PULSE_MS + 100)` was (R8's risk, A8).
 *
 * The anchor is the HiveClock ledger, `actbeat|<act.id>`, exactly as `HiveCssFloor.tsx:128`
 * anchors a flyer. A beat's `at` is in the act's own LOG-derived base and is never compared
 * with `clock.now()`: a log line carries `HH:MM:SS` with no date and a run with no `started_at`
 * anchors at the epoch, so the two bases differ by decades. `draws the same offsets whether the
 * run's log base is the epoch or a real started_at` is the test a base confusion fails.
 *
 * Suppression on mount is case (b), settled by the spec stage (run_4acea2) on this stage's ask:
 * the log tail a mount arrives with is HISTORY, and anchoring it at `sceneNow` would assert it
 * is happening now. It is expressed through the LEDGER, not a `useRef` — a ref resets on
 * remount while the ledger deliberately outlives the view, so a ref-based guard would suppress
 * an act the ledger says is still mid-flight (lg-hive-office-2869's "resume mid-animation").
 * All three cases are pinned below: mount-present, later-arrival, remount-mid-flight.
 */

import { render } from "@testing-library/react";
import { useEffect } from "react";

import type { LogLine } from "../../../../api/runLogTypes";
import { FLIGHT_MS, REACT_MS, WORK_MS } from "../../../../lib/hive/actBeats";
import { HiveClockHarness, manualClock } from "../../../../test/hiveClockHarness";
import { HiveClockProvider, useHiveClock, type HiveClockValue } from "../HiveClock";
import { HiveRunsMap, type HiveRunInput } from "../HiveRunsMap";

const T0 = Date.parse("2026-11-20T16:00:00Z");
/** The act's own envelope, in offsets from its `walk-in`: flight, then work, then the reaction. */
const RESULT_OFFSET = FLIGHT_MS + WORK_MS;

const tool = (text: string, time: string): LogLine => ({ tag: "TOOL", text, time });
const callLine = (name: string, subject: string, time: string) => tool(`call · ${name} · ${subject}`, time);
const okLine = (time: string) => tool("result\nok", time);
const failedLine = (time: string) => tool("result · failed\nboom", time);

function makeRun(lines: readonly LogLine[], overrides: Partial<HiveRunInput> = {}): HiveRunInput {
  return {
    runId: "r1",
    runCode: "run_a",
    agentId: "backend_implementer",
    skillName: "",
    stageKey: "implement",
    status: "running",
    startedAt: "2026-11-20T10:00:00Z",
    adapter: "claude",
    callLinesExpected: true,
    lines,
    logPending: false,
    logFailed: false,
    ...overrides,
  };
}

/** Reads the one clock the tree draws from, so a test can audit the motion ledger. */
let ledger: HiveClockValue | null = null;
function ClockProbe() {
  const clock = useHiveClock();
  useEffect(() => {
    ledger = clock;
  }, [clock]);
  return null;
}

/**
 * The provider stays mounted across every rerender, as it does in the app: the motion ledger
 * deliberately outlives the view beneath it, which is what makes a remount mid-flight resume.
 * `mounted` takes the map away and brings it back without taking the ledger with it.
 */
function tree(runs: readonly HiveRunInput[], clock: ReturnType<typeof manualClock>, mounted = true) {
  return (
    <HiveClockHarness clock={clock}>
      <ClockProbe />
      {mounted ? <HiveRunsMap runs={runs} onOpenRun={jest.fn()} /> : null}
    </HiveClockHarness>
  );
}

const pulses = (c: HTMLElement) => c.querySelectorAll(".hive-map__pulse");
const landed = (c: HTMLElement) => c.querySelectorAll(".hive-map__pulse--landed");
const failedPulses = (c: HTMLElement) => c.querySelectorAll(".hive-map__pulse--failed");
const actbeatKeys = () => (ledger?.ledgerKeys() ?? []).filter((k) => k.startsWith("actbeat|"));

afterEach(() => {
  ledger = null;
});

describe("presence comes from the beats, read at the injected clock (AC5, R6)", () => {
  // Poll 0 holds a finished call: history. Poll 1 adds a NEW act at another ring station.
  const poll0 = [callLine("Read", "a.ts", "10:00:01"), okLine("10:00:02")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];

  it("draws nothing for an act already in the log when the map mounts (spec answer (b))", () => {
    const clock = manualClock(T0);
    const { container } = render(tree([makeRun(poll0)], clock));
    expect(pulses(container)).toHaveLength(0);
    // Suppressed through the ledger, not a ref: the anchor exists, it is simply already spent.
    expect(actbeatKeys().length).toBeGreaterThan(0);
  });

  it("draws nothing for a log tail that arrives after the map's first render (spec answer (b))", () => {
    // The mount the APP actually performs. `HiveAgentMap` reads `r.data?.lines ?? EMPTY_LINES`
    // while the run-log query is pending, so the first render carries no lines at all and the
    // tail always lands on a later one. A guard keyed on the render count has already flipped
    // to "everything from here is news" by then, and the whole tail flies as if it had just
    // happened — which is what spec answer (b) exists to prevent.
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun([], { logPending: true })], clock));
    expect(pulses(container)).toHaveLength(0);

    rerender(tree([makeRun(poll0)], clock));
    expect(pulses(container)).toHaveLength(0);
    // Suppressed through the ledger, not a ref: the anchor exists, it is simply already spent.
    expect(actbeatKeys().length).toBeGreaterThan(0);

    // And the guard is not a blanket one: the next act really does arrive, and really does fly.
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);
  });

  it("flies an act that arrives after mount, for exactly FLIGHT_MS and not a frame longer", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    // R6-AC1: drawn at S, still drawn at S + FLIGHT_MS - 1, gone at S + FLIGHT_MS + 1.
    expect(pulses(container)).toHaveLength(1);

    clock.advance(FLIGHT_MS - 1);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);

    clock.advance(2);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
  });

  it("draws nothing at all during the work phase, between arrive and the reaction (D2)", () => {
    // Break: a `work` beat that drew a second moving thing, which D1 forbids outright.
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    clock.advance(FLIGHT_MS + 1);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
    expect(landed(container)).toHaveLength(0);
  });

  it("resumes a flight in progress across a remount, rather than restarting or dropping it", () => {
    // The third case the spec stage asked to be pinned: a `useRef`-based suppression passes
    // every test above and silently breaks this one, because the ref resets and the ledger does not.
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);
    const anchors = actbeatKeys();

    // The map goes away and comes back 800 ms into a 900 ms crossing — the provider, and so the
    // ledger, stays. A remount must find the same anchor, not record a fresh one.
    rerender(tree([makeRun(poll1)], clock, false));
    clock.advance(FLIGHT_MS - 100);
    rerender(tree([makeRun(poll1)], clock));
    expect(actbeatKeys()).toEqual(anchors);
    expect(pulses(container)).toHaveLength(1);

    clock.advance(200);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
  });
});

describe("a failed act's landed tint (AC5, R6-AC2, D2)", () => {
  const poll0 = [callLine("Read", "a.ts", "10:00:01"), okLine("10:00:02")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05"), failedLine("10:00:05")];

  it("tints the flight, holds the landed tint for REACT_MS, and drops it after", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(failedPulses(container)).toHaveLength(1);
    expect(landed(container)).toHaveLength(0);

    clock.advance(RESULT_OFFSET);
    rerender(tree([makeRun(poll1)], clock));
    expect(landed(container)).toHaveLength(1);
    expect(failedPulses(container)).toHaveLength(1);

    clock.advance(REACT_MS - 1);
    rerender(tree([makeRun(poll1)], clock));
    expect(landed(container)).toHaveLength(1);

    clock.advance(2);
    rerender(tree([makeRun(poll1)], clock));
    expect(landed(container)).toHaveLength(0);
    expect(pulses(container)).toHaveLength(0);
  });

  it("gives a SUCCESSFUL act no landed tint at any instant of its envelope (D2, 97.1% of acts)", () => {
    const okPoll1 = [...poll0, callLine("Bash", "npm test", "10:00:05"), okLine("10:00:05")];
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(okPoll1)], clock));
    for (const offset of [0, FLIGHT_MS - 1, RESULT_OFFSET, RESULT_OFFSET + REACT_MS - 1]) {
      clock.set(T0 + offset);
      rerender(tree([makeRun(okPoll1)], clock));
      expect({ offset, landed: landed(container).length }).toEqual({ offset, landed: 0 });
    }
  });
});

describe("the log base is never confused with the clock base (AC5, R1-AC2)", () => {
  const poll0 = [callLine("Read", "a.ts", "10:00:01"), okLine("10:00:02")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];

  it.each([
    ["a real started_at", "2026-11-20T10:00:00Z" as string | null],
    ["no started_at at all — the log base is the epoch", null],
  ])("draws the same offsets whether the log base is %s", (_name, startedAt) => {
    // 1,449 recorded runs have no `started_at` and absolutise at the epoch, so an implementation
    // that compared a beat's `at` with clock.now() draws nothing here and everything there —
    // and would pass on whichever of the two it was written against.
    const clock = manualClock(T0);
    const runs0 = [makeRun(poll0, { startedAt })];
    const runs1 = [makeRun(poll1, { startedAt })];
    const { container, rerender } = render(tree(runs0, clock));
    rerender(tree(runs1, clock));
    expect(pulses(container)).toHaveLength(1);
    clock.advance(FLIGHT_MS + 1);
    rerender(tree(runs1, clock));
    expect(pulses(container)).toHaveLength(0);
  });
});

describe("one pulse per act, uncapped at the lane count (AC5, D7)", () => {
  it("draws one pulse for a 40-call burst at one place, never forty", () => {
    const burst: LogLine[] = [];
    for (let i = 0; i < 40; i += 1) {
      const time = `10:01:${String(i).padStart(2, "0")}`;
      burst.push(callLine("Read", `f${i}.ts`, time), okLine(time));
    }
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun([])], clock));
    rerender(tree([makeRun(burst)], clock));
    // Forty consecutive Reads are one act (R1), so one journey across the Files spoke.
    expect(pulses(container)).toHaveLength(1);
  });

  it("draws one pulse per lane at the measured peak of 13 lanes, with no cap and no '+N'", () => {
    const clock = manualClock(T0);
    const quiet = Array.from({ length: 13 }, (_, i) =>
      makeRun([], { runId: `r${i}`, runCode: `run_${i}`, agentId: `agent_${i}` }),
    );
    const busy = Array.from({ length: 13 }, (_, i) =>
      makeRun([callLine("Read", `f${i}.ts`, "10:00:01")], {
        runId: `r${i}`,
        runCode: `run_${i}`,
        agentId: `agent_${i}`,
      }),
    );
    const { container, rerender } = render(tree(quiet, clock));
    rerender(tree(busy, clock));
    expect(pulses(container)).toHaveLength(13);
  });

  it("drops a truncated act's remaining beats with no fade and no held frame (D4, R5)", () => {
    // A newer act arrives mid-flight: toolActs R3 shows only the newer one, so the older act's
    // pulse simply stops being drawn. Break: an exit animation would be a second time source.
    const clock = manualClock(T0);
    const poll0 = [callLine("Read", "a.ts", "10:00:01")];
    const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:01")];
    const { container, rerender } = render(tree([makeRun([])], clock));
    rerender(tree([makeRun(poll0)], clock));
    expect(pulses(container)).toHaveLength(1);
    rerender(tree([makeRun(poll1)], clock));
    // Exactly one: the newer act's. Never two, and never a fading first one.
    expect(pulses(container)).toHaveLength(1);
    expect(container.querySelectorAll(".hive-map__pulse--files")).toHaveLength(0);
  });

  it("draws no choreography once the run leaves the active statuses (R5-AC3, toolActs R4)", () => {
    const clock = manualClock(T0);
    const poll0 = [callLine("Read", "a.ts", "10:00:01")];
    const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);
    rerender(tree([makeRun(poll1, { status: "awaiting_permission" })], clock));
    expect(pulses(container)).toHaveLength(0);
  });
});

describe("the station ring and the accessible name never tick (AC8, R7, D8)", () => {
  const openCall = [callLine("Read", "a.ts", "10:00:01")];

  function ringState(container: HTMLElement) {
    const svg = container.querySelector(".hive-map__svg")!;
    return {
      busy: svg.querySelectorAll(".hive-map__station-busy").length,
      multi: [...svg.querySelectorAll(".hive-map__station-multi")].map((n) => n.textContent),
      titles: [...svg.querySelectorAll("title")].map((n) => n.textContent),
      label: svg.getAttribute("aria-label"),
    };
  }

  it("leaves the busy ring, its ×N and its <title> unchanged as the clock passes the last beat", () => {
    // Two runs holding an open call at Files: `running` is 2, so the ×N superscript is drawn.
    const clock = manualClock(T0);
    const runs = [
      makeRun(openCall, { runId: "r1", runCode: "run_1", agentId: "agent_one" }),
      makeRun(openCall, { runId: "r2", runCode: "run_2", agentId: "agent_two" }),
    ];
    const { container, rerender } = render(tree(runs, clock));
    const before = ringState(container);
    expect(before.busy).toBe(1);
    expect(before.multi).toEqual(["×2"]);

    // Far past every beat of either act. The calls are still `running`: the log never closed them.
    clock.advance(60_000);
    rerender(tree(runs, clock));
    expect(ringState(container)).toEqual(before);
  });

  it("keeps the picture's aria-label byte-identical across two renders that differ only in the clock", () => {
    const clock = manualClock(T0);
    const runs = [makeRun(openCall)];
    const { container, rerender } = render(tree(runs, clock));
    const label = container.querySelector(".hive-map__svg")!.getAttribute("aria-label");
    expect(label).toContain("Station map");
    clock.advance(37_123);
    rerender(tree(runs, clock));
    expect(container.querySelector(".hive-map__svg")!.getAttribute("aria-label")).toBe(label);
  });

  it("adds no focusable element and no live region to the picture (D8)", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun([])], clock));
    rerender(tree([makeRun(openCall)], clock));
    const svg = container.querySelector(".hive-map__svg")!;
    expect(svg.querySelectorAll("[tabindex], [aria-live], button, a")).toHaveLength(0);
    expect(svg.getAttribute("role")).toBe("img");
  });
});

describe("a clock jump self-corrects (AC9, R8, D6)", () => {
  const poll0 = [callLine("Read", "a.ts", "10:00:01")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];

  it("draws no stale pulse and no stale landed tint after the clock jumps past the last beat", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);

    // R8-AC1: a throttled or hidden tab, or RunLogModal held open over the map.
    clock.advance(60_000);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
    expect(landed(container)).toHaveLength(0);
    // And no later render brings one back: the frame is a function of the instant, not of
    // how many timers fired while nobody was watching.
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
  });

  it("draws ZERO pulses for two acts whose envelopes both fell inside the jump, not two (R8-AC2)", () => {
    const clock = manualClock(T0);
    const quiet = [
      makeRun([], { runId: "r1", runCode: "run_1", agentId: "agent_one" }),
      makeRun([], { runId: "r2", runCode: "run_2", agentId: "agent_two" }),
    ];
    const arrived = [
      makeRun(poll1, { runId: "r1", runCode: "run_1", agentId: "agent_one" }),
      makeRun(poll1, { runId: "r2", runCode: "run_2", agentId: "agent_two" }),
    ];
    const { container, rerender } = render(tree(quiet, clock));
    rerender(tree(arrived, clock));
    expect(pulses(container)).toHaveLength(2);

    clock.advance(60_000);
    rerender(tree(arrived, clock));
    // Break: a queue drained on the next render would show both again — the catch-up burst.
    expect(pulses(container)).toHaveLength(0);
  });

  it("does not fly an act a second time when a run returns from awaiting_permission", () => {
    // A run alternates between `running` and `awaiting_permission` at a person's pace
    // (run_state.py:254), so a permission approval is routine. `shownBeats` returns null for
    // any non-active phase, so an anchor forgotten whenever the act stops being the SHOWN act
    // is re-recorded at the approval and the spent act crosses the spoke again.
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);
    const anchors = actbeatKeys();

    // The flight finishes, and then the run stops for a person.
    clock.advance(FLIGHT_MS + 1);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
    rerender(tree([makeRun(poll1, { status: "awaiting_permission" })], clock));
    expect(pulses(container)).toHaveLength(0);
    // The run is paused, not over: its anchors are still spent, not forgotten.
    expect(actbeatKeys()).toEqual(anchors);

    // The person approves. Nothing new happened in the log, so nothing may fly.
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
    clock.advance(FLIGHT_MS / 2);
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(0);
  });

  it("forgets the actbeat| anchor of an act no longer live, so nothing flies twice (R8-AC3)", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    const live = actbeatKeys();
    // Non-vacuous: a live act really does hold an anchor, so an empty ledger is not a pass.
    expect(live.length).toBeGreaterThan(0);

    clock.advance(60_000);
    // The run ends: nothing on it is live any more (toolActs R4).
    rerender(tree([makeRun(poll1, { status: "succeeded" })], clock));
    expect(actbeatKeys()).toEqual([]);
    expect(pulses(container)).toHaveLength(0);
  });
});

describe("the drawn crossing lasts as long as the keyframe, at every simulation speed", () => {
  /*
   * The speed control (HiveSimulationPanel.tsx:116-137) is rendered only on the office floor,
   * but `hiveSpeedIndex` is persisted (uiStore.ts:579) and the HiveClockProvider that carries it
   * sits ABOVE the view switch (HiveSimulationPanel.tsx:189) -- so a map opened after the floor
   * was left at 4x reads a scene clock running at 4x. `usePulses` measures `since` in SCENE ms
   * and compares it with FLIGHT_MS, while the keyframe it must stay in step with runs for
   * `--hive-map-pulse-ms: 900ms` of REAL time (HiveMapPicture.tsx:33). `HiveCssFloor.tsx:128`
   * divides the elapsed scene time by the multiplier for exactly this reason; `usePulses` does
   * not, so the line is pulled out of the DOM a quarter of the way across the spoke.
   */
  const poll0 = [callLine("Read", "a.ts", "10:00:01"), okLine("10:00:02")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];

  function speedTree(
    runs: readonly HiveRunInput[],
    clock: ReturnType<typeof manualClock>,
    speedMultiplier: number,
  ) {
    return (
      <HiveClockProvider clock={clock} speedMultiplier={speedMultiplier} timelineKey="speed">
        <HiveRunsMap runs={runs} onOpenRun={jest.fn()} />
      </HiveClockProvider>
    );
  }

  it.each([0.5, 1, 2, 4])("holds the pulse for the keyframe's whole crossing at %sx", (speed) => {
    const clock = manualClock(T0);
    const { container, rerender } = render(speedTree([makeRun(poll0)], clock, speed));
    rerender(speedTree([makeRun(poll1)], clock, speed));
    expect(pulses(container)).toHaveLength(1);

    // Half way through the 900 ms keyframe, in REAL time: the line is still crossing the spoke,
    // so the picture must still be drawing it, whatever the scene speed.
    clock.advance(FLIGHT_MS / 2);
    rerender(speedTree([makeRun(poll1)], clock, speed));
    expect(pulses(container)).toHaveLength(1);

    // And it is gone once the keyframe has finished, rather than held on a settled spoke.
    clock.advance(FLIGHT_MS / 2 + 1);
    rerender(speedTree([makeRun(poll1)], clock, speed));
    expect(pulses(container)).toHaveLength(0);
  });
});

describe("a hidden tab does not hold a flight and replay it on return (AC9, D6)", () => {
  /*
   * AC9 and D6 name "a throttled or hidden tab" as the case that must self-correct. Every test
   * above drives a MANUAL clock, which is spec A8's deliberate choice -- but it means none of
   * them exercises what the real clock does when the tab goes away: `HiveClock.tsx:63-66`
   * re-rates the SceneTimeline to 0 on `visibilitychange`, so scene time STOPS rather than
   * jumping. The act's envelope therefore never advances while the operator is elsewhere, and
   * the flight is still open when they come back -- so a call that finished ten minutes ago
   * flies across the spoke as if it had just happened, which is the stranded pulse this ticket
   * exists to remove.
   */
  const poll0 = [callLine("Read", "a.ts", "10:00:01"), okLine("10:00:02")];
  const poll1 = [...poll0, callLine("Bash", "npm test", "10:00:05")];

  function setHidden(hidden: boolean) {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event("visibilitychange"));
  }

  afterEach(() => setHidden(false));

  it("draws no pulse when the operator returns ten minutes into a 900 ms crossing", () => {
    const clock = manualClock(T0);
    const { container, rerender } = render(tree([makeRun(poll0)], clock));
    rerender(tree([makeRun(poll1)], clock));
    expect(pulses(container)).toHaveLength(1);

    // 100 ms in, the operator switches to another tab for ten minutes.
    clock.advance(100);
    setHidden(true);
    clock.advance(600_000);
    setHidden(false);
    rerender(tree([makeRun(poll1)], clock));

    // The call is ten minutes old. Nothing of its envelope is still true.
    expect(pulses(container)).toHaveLength(0);
  });
});
