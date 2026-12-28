import { act, render } from "@testing-library/react";

import {
  ERRAND_PAUSE_MS,
  IDLE_BEFORE_ERRAND_MS,
  MAX_RETAINED_ERRAND_CYCLES,
  poseAt,
  retainedErrandCycles,
  retarget,
  stableErrandIndex,
} from "../../../../lib/hive/agentMotion";
import type { HiveOfficeErrand } from "../../../../lib/hive/layouts/officeplaceLayout";
import { HIVE_WALK_TILES_PER_S } from "../../../../lib/hive/speed";
import { createOpenWalkGrid } from "../../../../lib/hive/pathfinding";
import { runBody } from "../../../../test/hiveRunBodies";
import { HIVE_FLYER_FADE_MS, hiveScaledMs } from "../../../../lib/hive/speed";
import { buildHiveWorld, type HiveArtifactFlight, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import type { Clock } from "../../../../lib/wallClock";
import { HiveClockProvider, useHiveClock, type HiveClockValue } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";

function makeFakeClock(initialMs: number): Clock & { advance(deltaMs: number): void } {
  let current = initialMs;
  return {
    now: () => current,
    advance: (deltaMs: number) => {
      current += deltaMs;
    },
  };
}

const runningBodies = () => [runBody({ id: "run-impl", agentId: "backend_implementer" })];

function makeFlight(index: number): HiveArtifactFlight {
  return {
    id: `flight-${index}`,
    triggerKey: `agent-${index}:pending->running`,
    kind: "diff",
    label: `Patch diff ${index}`,
    from: { x: 2, y: 2 },
    to: { x: 10, y: 6 },
  };
}

function worldWithFlights(flights: HiveArtifactFlight[]): HiveWorldModel {
  // runeplace has no baked scenery, so flyers are rendered (hasScenery === false).
  const base = buildHiveWorld(runningBodies(), { skin: "runeplace" });
  return { ...base, skin: "runeplace", flights };
}

function ClockProbe({ onClock }: { onClock: (value: HiveClockValue) => void }) {
  onClock(useHiveClock());
  return null;
}

describe("Bounded clock-seam state on a long-lived floor (R10, AC10)", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("AC10: evicts faded flights from HiveClockProvider ledger and bounds idle errand cycles over 24 h", () => {
    // --- Half A: HiveClockProvider ledger drops faded flights absent from model.flights ---
    const clock = makeFakeClock(10_000);
    const flyerFadeMs = hiveScaledMs(HIVE_FLYER_FADE_MS, 1);
    let clockValue: HiveClockValue | null = null;
    const capture = (v: HiveClockValue) => {
      clockValue = v;
    };

    const { rerender } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <ClockProbe onClock={capture} />
        <HiveCssFloor model={worldWithFlights([])} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    const FLIGHT_COUNT = 50;
    let sizeAfter1 = -1;
    for (let i = 0; i < FLIGHT_COUNT; i++) {
      rerender(
        <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
          <ClockProbe onClock={capture} />
          <HiveCssFloor model={worldWithFlights([makeFlight(i)])} speedMultiplier={1} />
        </HiveClockProvider>,
      );

      clock.advance(flyerFadeMs + 100);
      rerender(
        <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
          <ClockProbe onClock={capture} />
          <HiveCssFloor model={worldWithFlights([])} speedMultiplier={1} />
        </HiveClockProvider>,
      );

      if (i === 0) sizeAfter1 = clockValue!.ledgerKeys().length;
    }

    const keysAfterN = clockValue!.ledgerKeys();
    const flyerKeysAfterN = keysAfterN.filter((k) => k.startsWith("flyer:"));
    expect(flyerKeysAfterN).toEqual([]);
    expect(keysAfterN.length).toBe(sizeAfter1);

    // --- Half B: idle agent errand schedule retains a constant bounded window over 24 h ---
    const grid = createOpenWalkGrid(12, 12);
    const desk = { x: 1, y: 1 };
    const errands: HiveOfficeErrand[] = [
      {
        id: "coffee",
        label: "Coffee run",
        stand: { x: 5, y: 1 },
        object: { id: "coffee-machine", label: "Coffee machine", tile: { x: 5, y: 0 } },
      },
      {
        id: "printer",
        label: "Printer",
        stand: { x: 1, y: 5 },
        object: { id: "printer", label: "Printer", tile: { x: 0, y: 5 } },
      },
    ];
    const seg = retarget(null, desk, 0, grid, desk);

    const ONE_HOUR_MS = 3_600_000;
    const TWENTY_FOUR_HOURS_MS = 86_400_000;
    const STEP_MS = 60_000;

    let retainedAt1h = -1;
    for (let tau = 0; tau <= TWENTY_FOUR_HOURS_MS; tau += STEP_MS) {
      poseAt(seg, errands, desk, "idle", tau, "agent-1", grid);
      if (tau === ONE_HOUR_MS) {
        retainedAt1h = retainedErrandCycles(seg);
      }
    }
    const retainedAt24h = retainedErrandCycles(seg);

    expect(retainedAt1h).toBeGreaterThan(0);
    expect(retainedAt1h).toBeLessThanOrEqual(MAX_RETAINED_ERRAND_CYCLES);
    expect(retainedAt24h).toBeLessThanOrEqual(MAX_RETAINED_ERRAND_CYCLES);
    expect(retainedAt24h).toBe(retainedAt1h);

    // Break-pass (R10c): absolute cycle index salt and backward query must match analytical cycle.
    // Both errands are 4 tiles from desk on an open grid, so every cycle has identical duration.
    const legMs = (4 / HIVE_WALK_TILES_PER_S) * 1000;
    const cycleDurationMs = IDLE_BEFORE_ERRAND_MS + legMs + ERRAND_PAUSE_MS + legMs;

    // Sample a late cycle (cycle 500) to kill relative-index salt mutations.
    const lateCycleIndex = 500;
    const lateWalkTau = lateCycleIndex * cycleDurationMs + IDLE_BEFORE_ERRAND_MS + 300;
    const latePose = poseAt(seg, errands, desk, "idle", lateWalkTau, "agent-1", grid);
    const expectedLateSpot = errands[stableErrandIndex("agent-1", errands.length, lateCycleIndex + 1)]!;
    expect(latePose.walking).toBe(true);
    expect(latePose.errandLabel).toBe(expectedLateSpot.label);

    // Backward query to cycle 0 after 24 h must recompute accurately and stay bounded.
    const earlyTau = IDLE_BEFORE_ERRAND_MS + 400;
    const earlyPoseAfter24h = poseAt(seg, errands, desk, "idle", earlyTau, "agent-1", grid);
    const expectedEarlySpot = errands[stableErrandIndex("agent-1", errands.length, 1)]!;
    expect(earlyPoseAfter24h.walking).toBe(true);
    expect(earlyPoseAfter24h.errandLabel).toBe(expectedEarlySpot.label);
    expect(retainedErrandCycles(seg)).toBeLessThanOrEqual(MAX_RETAINED_ERRAND_CYCLES);
  });

  // Break-pass (R10a): evicting on elapsed>=fade while the flight is still in model.flights would
  // cause firstSeen to re-init on the expiry-tick rerender and replay the flyer.
  it("does not replay an expired flyer while it remains in model.flights, and evicts once absent", () => {
    const clock = makeFakeClock(20_000);
    const flyerFadeMs = hiveScaledMs(HIVE_FLYER_FADE_MS, 1);
    const flight = makeFlight(99);
    const world = worldWithFlights([flight]);
    let clockValue: HiveClockValue | null = null;
    const capture = (v: HiveClockValue) => {
      clockValue = v;
    };

    const { container, rerender } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <ClockProbe onClock={capture} />
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );
    expect(container.querySelector(".hive-css__flyer")).not.toBeNull();

    // Advance past fade and let the expiry timer rerender with the SAME model.flights.
    clock.advance(flyerFadeMs + 50);
    act(() => {
      jest.advanceTimersByTime(flyerFadeMs + 50);
    });
    expect(container.querySelector(".hive-css__flyer")).toBeNull();

    // Once the flight leaves model.flights on the next poll, its ledger key is evicted.
    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <ClockProbe onClock={capture} />
        <HiveCssFloor model={worldWithFlights([])} speedMultiplier={1} />
      </HiveClockProvider>,
    );
    expect(clockValue!.ledgerKeys().filter((k) => k.startsWith("flyer:"))).toEqual([]);
  });

  /**
   * Criterion 7 (lg-hive-office-3540): the `body:` half of the bound AC10 holds for
   * flights. Each body on the floor carries its `AgentSegment` in the clock ledger so
   * its walk outlives a remount — which creates exactly the leak `forgetAbsentFlyers`
   * exists to prevent, one key per run that ever appeared.
   *
   * OPEN: no `body:` key exists today, so the first assertion is the red one. Both
   * halves are here because the delete alone is not enough: a run that disappears
   * while the floor is UNMOUNTED leaves no body to delete, so the layout effect must
   * also sweep (spec fb681581, D-4).
   */
  it("criterion 7: holds one body: ledger entry per body and none for one that has left", () => {
    const clock = makeFakeClock(10_000);
    let clockValue: HiveClockValue | null = null;
    const capture = (v: HiveClockValue) => {
      clockValue = v;
    };
    const withRuns = (ids: readonly string[]): HiveWorldModel =>
      buildHiveWorld(
        ids.map((id) => runBody({ id, agentId: "backend_implementer" })),
        { skin: "runeplace" },
      );
    const tree = (model: HiveWorldModel | null) => (
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <ClockProbe onClock={capture} />
        {model ? <HiveCssFloor model={model} speedMultiplier={1} /> : null}
      </HiveClockProvider>
    );
    const bodyKeys = () => clockValue!.ledgerKeys().filter((k) => k.startsWith("body:")).sort();
    const onFloor = (container: HTMLElement, id: string) =>
      container.querySelector(`.hive-css__agent[data-run-id="${id}"]`) !== null;

    const { container, rerender } = render(tree(withRuns(["run-a", "run-b"])));
    expect(bodyKeys()).toEqual(["body:run-a", "body:run-b"]);

    // (a) run-b departs: its walk-out runs to the door and the body is removed, and
    // its key goes with it rather than outliving it.
    rerender(tree(withRuns(["run-a"])));
    for (let n = 0; n < 200 && onFloor(container, "run-b"); n += 1) {
      clock.advance(50);
      act(() => {
        jest.advanceTimersByTime(50);
      });
    }
    expect(onFloor(container, "run-b")).toBe(false);
    expect(bodyKeys()).toEqual(["body:run-a"]);

    // (b) run-a is removed while the floor is UNMOUNTED. There is no body left to
    // delete the key, so the remount has to sweep it.
    rerender(tree(null));
    expect(container.querySelector(".hive-css")).toBeNull();
    rerender(tree(withRuns([])));
    expect(bodyKeys()).toEqual([]);
  });

  /**
   * The scene registry's cap evicts the LONGEST-LIVED timeline, not the least
   * recently used (`lg-hive-office-3540`, criterion 11).
   *
   * `HiveClock.tsx`'s `scenes` map holds at most `MAX_SCENES` (32) timelines and drops
   * them in INSERTION order, deliberately not refreshing a key's age when it is
   * re-acquired. Its written reason — "the cap is set far above the number of
   * timelines any one session has open" — does not hold: `ArtifactPaneBody` mounts a
   * provider keyed `agents:<ticket id>` for every ticket whose Agents tab is opened
   * and never releases it, so 32 tickets in one session is an ordinary operator
   * session, not an extreme one. Because `machine-floor` is acquired first and its
   * age is never refreshed, it is the FIRST scene evicted.
   *
   * What that costs is exactly what this ticket fixed: the next route change away
   * from the Machine floor and back finds no `body:` entry to recall, and every body
   * is seated at its desk mid-stride. Eviction has to be by last use.
   */
  it("criterion 11: keeps the machine-floor timeline when a session opens 32 other panes", () => {
    let floorClock: HiveClockValue | null = null;
    const capture = (v: HiveClockValue) => {
      floorClock = v;
    };
    // The long-lived floor, acquired first, mid-walk.
    render(
      <HiveClockProvider speedMultiplier={1} timelineKey="machine-floor">
        <ClockProbe onClock={capture} />
      </HiveClockProvider>,
    );
    floorClock!.store("body:run-a", { walking: true });
    expect(floorClock!.ledgerKeys()).toEqual(["body:run-a"]);

    // The operator works through 32 tickets' Agents tabs. Each mounts and unmounts a
    // provider under its own `agents:<ticket id>`; nothing releases the scene.
    for (let n = 0; n < 32; n += 1) {
      const pane = render(
        <HiveClockProvider speedMultiplier={1} timelineKey={`agents:ticket-${n}`}>
          <ClockProbe onClock={() => {}} />
        </HiveClockProvider>,
      );
      pane.unmount();
    }

    // Back to the Machine floor: a route change re-acquires by key.
    let resumed: HiveClockValue | null = null;
    render(
      <HiveClockProvider speedMultiplier={1} timelineKey="machine-floor">
        <ClockProbe onClock={(v) => (resumed = v)} />
      </HiveClockProvider>,
    );
    expect(resumed!.ledgerKeys()).toEqual(["body:run-a"]);
  });

  // Break-pass (R10a + AC4): unmounting the floor must NOT evict active ledger entries.
  it("preserves an in-flight flyer ledger entry across floor unmount and remount", () => {
    const clock = makeFakeClock(30_000);
    const world = worldWithFlights([makeFlight(7)]);

    const { container, rerender } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    clock.advance(200);
    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        {null}
      </HiveClockProvider>,
    );
    expect(container.querySelector(".hive-css")).toBeNull();

    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );
    const flyer = container.querySelector<HTMLElement>(".hive-css__flyer");
    expect(flyer).not.toBeNull();
    expect(Number.parseFloat(flyer!.style.animationDelay.replace("ms", ""))).toBeCloseTo(-200, 1);
  });
});
