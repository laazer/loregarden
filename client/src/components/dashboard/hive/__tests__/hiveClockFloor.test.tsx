import { act, render } from "@testing-library/react";

import { tilePercent } from "../../../../lib/hive/coords";
import { poseAt, retarget, type AgentSegment } from "../../../../lib/hive/agentMotion";
import type { HiveLayout } from "../../../../lib/hive/layouts";
import type { TilePoint } from "../../../../lib/hive/pathfinding";
import { HIVE_WALK_TILES_PER_S } from "../../../../lib/hive/speed";
import { HIVE_FLYER_FADE_MS, hiveScaledMs } from "../../../../lib/hive/speed";
import { buildHiveWorld, type HiveAgentState, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import { wallClock, type Clock } from "../../../../lib/wallClock";
import { HiveClockProvider, useHiveClock, type HiveClockValue } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";
import { POLL_MS } from "../hiveMapText";
import { runBody } from "../../../../test/hiveRunBodies";
import { captureFrames, mockReducedMotion } from "../../../../test/hiveBundleFixture";

function makeFakeClock(initialMs: number): Clock & { set(ms: number): void; advance(deltaMs: number): void } {
  let current = initialMs;
  return {
    now: () => current,
    set: (ms: number) => {
      current = ms;
    },
    advance: (deltaMs: number) => {
      current += deltaMs;
    },
  };
}

const runningBodies = () => [runBody({ id: "run-impl", agentId: "backend_implementer" })];

function worldWithWalkAndFlight(): HiveWorldModel {
  // buildHiveWorld resolves a disabled skin to officeplace, whose baked scenery hides flyers;
  // runeplace's sprites have no scenery, so flyers are rendered (hasScenery === false).
  const base = buildHiveWorld(runningBodies(), { skin: "runeplace" });
  return {
    ...base,
    skin: "runeplace",
    flights: [
      {
        id: "flight-1",
        triggerKey: "flight-1",
        kind: "diff",
        label: "Patch diff",
        from: { x: 2, y: 2 },
        to: { x: 10, y: 6 },
      },
    ],
  };
}

/**
 * The walk these cases are written over, and why it is the only one available.
 *
 * `travellingAgent()` used to look for an agent whose `target` differs from its
 * `desk`. `worldModel.ts` sets `target: {...seat}, desk: {...seat}` for every body
 * by decision (R6-d, "the desk, always"), so that helper threw unconditionally and
 * the three `it.failing` cases below failed in their own fixture rather than on the
 * floor's shape — a case that was red on "fixture has no agent" and green after the
 * floor changes would have proved nothing (spec fb681581, D-8).
 *
 * The floor's only walks are door→desk (a newly-seen run), desk→door (a departed
 * run) and desk→desk (a re-seat). `startWalkIn` builds the first by rendering with
 * no bodies and then with one, and finds the body by `[data-run-id]` — floorHarness's
 * own declared DOM contract — rather than by a `title` HiveCssAgent does not render.
 */
const WALK_RUN_ID = "run-impl";

function worldWithBodies(ids: readonly string[]): HiveWorldModel {
  const base = buildHiveWorld(
    ids.map((id) => runBody({ id, agentId: "backend_implementer" })),
    { skin: "runeplace" },
  );
  return { ...base, skin: "runeplace", flights: [] };
}

/**
 * The tile a body walks in from: the layout's first door, centred. Mirrors
 * `useFloorMotion`'s own `entryTile`, which it does not export.
 */
function entryTile(layout: HiveLayout): TilePoint {
  const door = layout.doors[0];
  if (!door) return { ...layout.waitingPosition };
  return { x: door.x + Math.floor(door.w / 2), y: door.y + Math.floor(door.h / 2) };
}

/** How long `segment`'s walk lasts — `agentMotion`'s own polyline length, which it keeps private. */
function walkDurationMs(segment: AgentSegment): number {
  let length = 0;
  let last = segment.from;
  for (const point of segment.path) {
    const step = Math.hypot(point.x - last.x, point.y - last.y);
    if (step === 0) continue;
    length += step;
    last = point;
  }
  return (length / HIVE_WALK_TILES_PER_S) * 1000;
}

function bodyElement(container: HTMLElement, id = WALK_RUN_ID): HTMLElement {
  const el = container.querySelector<HTMLElement>(`.hive-css__agent[data-run-id="${id}"]`);
  if (!el) throw new Error(`no body for ${id}`);
  return el;
}

function positionOf(container: HTMLElement, id = WALK_RUN_ID): { left: string; top: string } {
  const el = bodyElement(container, id);
  return { left: el.style.left, top: el.style.top };
}

function ClockProbe({ onClock }: { onClock: (value: HiveClockValue) => void }) {
  onClock(useHiveClock());
  return null;
}

interface WalkIn {
  container: HTMLElement;
  clock: Clock & { set(ms: number): void; advance(deltaMs: number): void };
  world: HiveWorldModel;
  agent: HiveAgentState;
  /** The segment the floor's walk-in is a reading of. */
  segment: AgentSegment;
  /** Scene ms the walk began at. */
  t0: number;
  /**
   * The scene instant the clock is at NOW.
   *
   * Read rather than computed, because `t0 + advanced` and the clock's own answer are
   * not the same double: `SceneTimeline` works out `(wallNow - anchorWall) * rate`, and
   * for a walk whose duration is not a dyadic fraction (9 tiles / 4.5 per s) the two
   * differ in the last bits — which `tilePercent` then renders as `30%` against
   * `30.000000000000004%`. The criterion is about the instant the floor was drawn at,
   * so that is the instant to ask `poseAt` about.
   */
  sceneNow(): number;
  durationMs: number;
  /** Where the body stands at scene instant `at`, as CSS left/top. */
  poseStyleAt(at: number): { left: string; top: string };
  /** Is the body still walking at `at`? A fixture guard, not a claim. */
  walkingAt(at: number): boolean;
  /** Re-render the floor at the clock's current instant: no timer, no rAF frame. */
  repaint(): void;
  /** Unmount the floor, leaving `HiveClockProvider` — and its ledger — mounted. */
  unmountFloor(): void;
  ledgerKeys(): string[];
}

function startWalkIn(startMs: number): WalkIn {
  const clock = makeFakeClock(startMs);
  const world = worldWithBodies([WALK_RUN_ID]);
  const empty = worldWithBodies([]);
  let clockValue: HiveClockValue | null = null;
  const tree = (model: HiveWorldModel | null) => (
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
      <ClockProbe onClock={(v) => (clockValue = v)} />
      {model ? <HiveCssFloor model={model} speedMultiplier={1} /> : null}
    </HiveClockProvider>
  );
  // First paint with nobody on the floor, so the body that appears next is newly
  // SEEN and walks in from the door. A body present at first paint is placed at
  // its desk and never walks.
  const { container, rerender } = render(tree(empty));
  rerender(tree(world));

  const agent = world.agents[0]!;
  const t0 = clockValue!.sceneNow();
  const segment = retarget(null, agent.desk, t0, world.layout.walkGrid, agent.desk, entryTile(world.layout));
  const pose = (at: number) =>
    poseAt(segment, [], agent.desk, agent.motion, at, agent.id, world.layout.walkGrid);
  return {
    container,
    clock,
    world,
    agent,
    segment,
    t0,
    sceneNow: () => clockValue!.sceneNow(),
    durationMs: walkDurationMs(segment),
    poseStyleAt: (at) => tilePercent(pose(at).tile, world.layout.map),
    walkingAt: (at) => pose(at).walking,
    repaint: () => rerender(tree(world)),
    unmountFloor: () => rerender(tree(null)),
    ledgerKeys: () => clockValue!.ledgerKeys(),
  };
}

/** Where the walk starts, so a case can say "it is no longer standing at the door". */
function doorStyle(walk: WalkIn): { left: string; top: string } {
  return tilePercent(entryTile(walk.world.layout), walk.world.layout.map);
}

function parsePercent(val: string): number {
  return Number.parseFloat(val.replace("%", ""));
}

function parseMs(val: string): number {
  return Number.parseFloat(val.replace("ms", ""));
}

describe("HiveClockProvider contract (R1)", () => {
  it("throws a named error when useHiveClock is called outside a provider", () => {
    function BareConsumer() {
      useHiveClock();
      return null;
    }
    const spy = jest.spyOn(console, "error").mockImplementation(() => {});
    try {
      expect(() => render(<BareConsumer />)).toThrow(/HiveClockProvider/);
    } finally {
      spy.mockRestore();
    }
  });
});

describe("HiveCssFloor injected clock (AC2, AC3, AC4, AC5, AC7)", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  // OPEN: lg-hive-office-3540 — main's `useFloorMotion` integrates body position
  // from rAF deltas, so a body's place is path state rather than a function of
  // scene time. `it.failing` is the client's `xfail(strict=True)`: it passes
  // while the assertion fails and turns the suite red the moment the floor
  // takes its bodies from the clock, which is when the marker comes off.
  it("AC2: places a walking agent at poseAt(T) with no timers advanced", () => {
    const walk = startWalkIn(10_000);
    // Strictly INSIDE the walk (spec D-1). T = t0 does not satisfy criterion 1:
    // a floor that integrates deltas also has the body at its start tile then.
    walk.clock.advance(walk.durationMs / 2);
    const at = walk.sceneNow();
    expect(at).toBeGreaterThan(walk.t0);
    expect(at).toBeLessThan(walk.t0 + walk.durationMs);
    // A React render. No timer advanced, no rAF frame pumped, between here and the read.
    walk.repaint();

    expect(walk.walkingAt(at)).toBe(true);
    expect(positionOf(walk.container)).toEqual(walk.poseStyleAt(at));
  });

  it("AC3: rendering the same models at the same injected now twice produces identical innerHTML", () => {
    const world = worldWithWalkAndFlight();
    const clockA = makeFakeClock(50_000);
    const clockB = makeFakeClock(50_000);

    const a = render(
      <HiveClockProvider clock={clockA} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );
    const b = render(
      <HiveClockProvider clock={clockB} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    expect(a.container.innerHTML).toBe(b.container.innerHTML);
  });

  // OPEN: lg-hive-office-3540 — main's `useFloorMotion` integrates body position
  // from rAF deltas, so a body's place is path state rather than a function of
  // scene time. `it.failing` is the client's `xfail(strict=True)`: it passes
  // while the assertion fails and turns the suite red the moment the floor
  // takes its bodies from the clock, which is when the marker comes off.
  it("AC4: unmounting and remounting the floor mid-walk resumes position and bob animation-delay", () => {
    const walk = startWalkIn(20_000);
    const at = walk.t0 + walk.durationMs / 2;
    walk.clock.advance(at - walk.t0);
    walk.repaint();

    const before = bodyElement(walk.container);
    const avatarBefore = before.querySelector<HTMLElement>(".hive-css__agent-avatar");
    expect(avatarBefore).not.toBeNull();
    const leftBefore = parsePercent(before.style.left);
    const topBefore = parsePercent(before.style.top);
    const delayBefore = parseMs(avatarBefore!.style.animationDelay || "0ms");
    // Mid-walk, not still at the door. Without this guard the comparison below is
    // "the door equals the door" and passes against a floor that never moved.
    expect(positionOf(walk.container)).not.toEqual(doorStyle(walk));
    // A negative delay is what proves the bob is PHASED rather than restarted.
    expect(delayBefore).toBeLessThan(0);

    // Unmount ONLY the floor, keeping HiveClockProvider — and its ledger — mounted.
    walk.unmountFloor();
    expect(walk.container.querySelector(".hive-css")).toBeNull();

    // Remount at the same clock instant.
    walk.repaint();

    const after = bodyElement(walk.container);
    const avatarAfter = after.querySelector<HTMLElement>(".hive-css__agent-avatar");
    const leftAfter = parsePercent(after.style.left);
    const topAfter = parsePercent(after.style.top);
    const delayAfter = parseMs(avatarAfter!.style.animationDelay || "0ms");

    const maxTileDelta = HIVE_WALK_TILES_PER_S * 0.016;
    const maxLeftPctDelta = (maxTileDelta / walk.world.layout.map.width) * 100;
    const maxTopPctDelta = (maxTileDelta / walk.world.layout.map.height) * 100;

    expect(Math.abs(leftAfter - leftBefore)).toBeLessThanOrEqual(maxLeftPctDelta);
    expect(Math.abs(topAfter - topBefore)).toBeLessThanOrEqual(maxTopPctDelta);
    expect(Math.abs(delayAfter - delayBefore)).toBeLessThanOrEqual(16);
  });

  it("leaves an idle body at its desk for a scene minute: the floor passes poseAt no errands", () => {
    // Break-pass for spec R5 risk 6 and C-4. `poseAt` reaches its errand branch only
    // when `motion === "idle"`, which an unlive body has, so handing it
    // `layout.errands` instead of `[]` would send a body that is merely stale
    // wandering off to the coffee machine after IDLE_BEFORE_ERRAND_MS. R23-d cannot
    // see that — the floor renders no errand attribute either way — so the symptom
    // this names is the position itself.
    const clock = makeFakeClock(90_000);
    const world: HiveWorldModel = {
      ...buildHiveWorld([runBody({ id: WALK_RUN_ID, liveness: "stale" })], { skin: "runeplace" }),
      skin: "runeplace",
      flights: [],
    };
    expect(world.agents[0]!.motion).toBe("idle");

    const tree = () => (
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>
    );
    const { container, rerender } = render(tree());
    const deskStyle = tilePercent(world.agents[0]!.desk, world.layout.map);
    expect(positionOf(container)).toEqual(deskStyle);

    // Well past IDLE_BEFORE_ERRAND_MS (4500) plus a walk and a pause.
    clock.advance(60_000);
    for (let n = 0; n < 20; n += 1) {
      act(() => {
        jest.advanceTimersByTime(16);
      });
    }
    rerender(tree());

    expect(positionOf(container)).toEqual(deskStyle);
    expect(bodyElement(container).dataset.atDesk).toBe("true");
  });

  it("AC5: flyer renders with negative animation-delay -(elapsed)ms and vanishes after flyerFadeMs", () => {
    const clock = makeFakeClock(30_000);
    const world = worldWithWalkAndFlight();
    const flyerFadeMs = hiveScaledMs(HIVE_FLYER_FADE_MS, 1);

    const { container, rerender } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    // Advance by e = 400ms and re-render to inspect declarative phase.
    clock.advance(400);
    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    const flyer = container.querySelector<HTMLElement>(".hive-css__flyer");
    expect(flyer).not.toBeNull();
    expect(parseMs(flyer!.style.animationDelay)).toBeCloseTo(-400, 1);

    // Advance past flyerFadeMs: flyer must be absent from the DOM.
    clock.advance(flyerFadeMs);
    act(() => {
      jest.advanceTimersByTime(flyerFadeMs);
    });
    expect(container.querySelector(".hive-css__flyer")).toBeNull();
  });

  // OPEN: lg-hive-office-3540 — main's `useFloorMotion` integrates body position
  // from rAF deltas, so a body's place is path state rather than a function of
  // scene time. `it.failing` is the client's `xfail(strict=True)`: it passes
  // while the assertion fails and turns the suite red the moment the floor
  // takes its bodies from the clock, which is when the marker comes off.
  it("AC7: hidden tab freezes walk across a 5s span and resumes from that spot on unhide", () => {
    let hidden = false;
    const origDesc = Object.getOwnPropertyDescriptor(document, "hidden");
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => hidden,
    });

    try {
      const walk = startWalkIn(40_000);

      // 300 scene ms in, which is mid-walk on any door-to-desk path this layout has.
      walk.clock.advance(300);
      act(() => {
        jest.advanceTimersByTime(16);
      });
      const frozen = positionOf(walk.container);
      expect(frozen).not.toEqual(doorStyle(walk));

      // Hidden: HiveClock re-rates scene time to 0, so 5s of wall clock is 0 scene ms.
      // Frames keep being pumped on purpose — a floor that still integrates rAF deltas
      // moves here, and that is exactly what this half names.
      hidden = true;
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      walk.clock.advance(5000);
      // Twenty frames, not two: the loop steps once per 1000/15 ms of frame time, so
      // a handful of 16 ms pumps can leave even an integrating floor where it stood
      // and the freeze half would pass by accident.
      for (let n = 0; n < 20; n += 1) {
        act(() => {
          jest.advanceTimersByTime(16);
        });
      }
      walk.repaint();
      expect(positionOf(walk.container)).toEqual(frozen);

      // Unhidden: 400 more ms of scene time, so the body is at 700 — not at 5400.
      hidden = false;
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      walk.clock.advance(400);
      act(() => {
        jest.advanceTimersByTime(16);
      });
      walk.repaint();

      const resumed = walk.t0 + 700;
      expect(walk.walkingAt(resumed)).toBe(true);
      expect(positionOf(walk.container)).toEqual(walk.poseStyleAt(resumed));
      expect(positionOf(walk.container)).not.toEqual(walk.poseStyleAt(walk.t0 + 5400));
    } finally {
      if (origDesc) {
        Object.defineProperty(document, "hidden", origDesc);
      } else {
        Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
      }
    }
  });

  // OPEN: lg-hive-office-3540 — criterion 4, the guard over the whole class of
  // rAF-pumping walk harnesses (spec fb681581, R3). Under this change scene time,
  // not the frame, is what a walk reads; a harness nobody listed fails this case
  // too, because its walk simply will not progress.
  it("criterion 4: pumping rAF without advancing scene time moves no body", () => {
    const walk = startWalkIn(50_000);

    // Get the body mid-walk in a way BOTH shapes agree on — the clock moves AND a
    // frame is pumped — so what follows is about the frame alone.
    walk.clock.advance(walk.durationMs / 2);
    act(() => {
      jest.advanceTimersByTime(16);
    });
    const held = positionOf(walk.container);
    expect(held).not.toEqual(doorStyle(walk));

    // Scene time held still: ten or more frames must leave left/top byte-identical.
    for (let n = 0; n < 12; n += 1) {
      act(() => {
        jest.advanceTimersByTime(16);
      });
    }
    expect(positionOf(walk.container)).toEqual(held);

    // And the clock IS what moves it, so the case is not passing on a dead floor.
    // Break-pass: asserted against poseAt rather than merely "changed", because the
    // per-frame imperative paint and the React render are two call sites and nothing
    // else would say which of them is right if they drifted (spec C-6).
    walk.clock.advance(200);
    act(() => {
      jest.advanceTimersByTime(16);
    });
    const at = walk.sceneNow();
    expect(positionOf(walk.container)).not.toEqual(held);
    expect(walk.walkingAt(at)).toBe(true);
    expect(positionOf(walk.container)).toEqual(walk.poseStyleAt(at));
  });

  // OPEN: lg-hive-office-3540 — criterion 10. Nothing writes an animationDelay on a
  // body avatar today, so this reads 0ms.
  it("criterion 10: the bob is phased by -(walkElapsedMs mod 500)ms, not re-keyed", () => {
    const walk = startWalkIn(60_000);
    const at = walk.t0 + walk.durationMs / 2;
    walk.clock.advance(at - walk.t0);
    walk.repaint();

    const pose = poseAt(
      walk.segment,
      [],
      walk.agent.desk,
      walk.agent.motion,
      at,
      walk.agent.id,
      walk.world.layout.walkGrid,
    );
    expect(pose.walking).toBe(true);
    // 500ms, not 450ms: HiveCssFloor.css:1118-1120 (`--walk-in|--walk-out`, 0.5s) and
    // :221 (`--walking`, 0.45s) have equal specificity and a walking body carries both
    // classes, so the later rule wins. This guard fails if the two agreed here, which
    // would make the case blind to the wrong modulus.
    expect(pose.walkElapsedMs % 500).not.toBeCloseTo(pose.walkElapsedMs % 450, 3);

    const node = bodyElement(walk.container);
    const avatar = node.querySelector<HTMLElement>(".hive-css__agent-avatar")!;
    expect(parseMs(avatar.style.animationDelay || "0ms")).toBeCloseTo(-(pose.walkElapsedMs % 500), 3);

    // D4: the bob is resumed by that delay and never by re-keying the element, which
    // would unmount it every frame and lose MachineFloorView's focus return.
    walk.clock.advance(100);
    walk.repaint();
    act(() => {
      jest.advanceTimersByTime(16);
    });
    expect(bodyElement(walk.container)).toBe(node);
  });
});

describe("Production clock and polling cadence (AC9)", () => {
  it("wallClock delegates to Date.now() and POLL_MS remains 2000", () => {
    const spy = jest.spyOn(Date, "now").mockReturnValue(1_700_000_000_000);
    try {
      expect(wallClock.now()).toBe(1_700_000_000_000);
    } finally {
      spy.mockRestore();
    }
    expect(POLL_MS).toBe(2000);
  });

  it("HiveClockProvider defaults its clock to wallClock", () => {
    // The per-ticket panel that used to mount it is gone (lg-hive-workplace-900);
    // the floor's production host is MachineFloorView, whose own suite renders
    // through it and would throw on a missing provider. What is this test's to
    // hold is the default: a provider mounted without a `clock` reads Date.now().
    let seen: number | null = null;
    function Probe() {
      seen = useHiveClock().sceneNow();
      return null;
    }
    const spy = jest.spyOn(Date, "now").mockReturnValue(1_700_000_000_000);
    try {
      render(
        <HiveClockProvider speedMultiplier={1} timelineKey="default-clock">
          <Probe />
        </HiveClockProvider>,
      );
    } finally {
      spy.mockRestore();
    }
    expect(seen).toBe(0);
  });
});

describe("reduced motion: the scene-time rewrite introduces no frame (criterion 8)", () => {
  const realRaf = window.requestAnimationFrame;
  const realCancel = window.cancelAnimationFrame;
  const realMatchMedia = window.matchMedia;

  afterEach(() => {
    window.requestAnimationFrame = realRaf;
    window.cancelAnimationFrame = realCancel;
    window.matchMedia = realMatchMedia;
  });

  it("places an arriving body at its desk, schedules zero frames, and resumes nothing on remount", () => {
    mockReducedMotion(true);
    const frames = captureFrames();
    const walk = startWalkIn(80_000);
    const deskStyle = tilePercent(walk.agent.desk, walk.world.layout.map);

    // The CALL COUNT, not "no frame pending": a loop that requests one and cancels
    // it has still woken the tab up (spec R4, C8).
    expect(frames.request).toHaveBeenCalledTimes(0);
    expect(bodyElement(walk.container).dataset.atDesk).toBe("true");
    expect(positionOf(walk.container)).toEqual(deskStyle);

    // Even with scene time well past where a walk would have ended, there is no walk
    // to resume: a remount re-places the body at its desk and still asks for no frame.
    walk.clock.advance(walk.durationMs * 2);
    walk.unmountFloor();
    walk.repaint();

    expect(frames.request).toHaveBeenCalledTimes(0);
    expect(bodyElement(walk.container).dataset.atDesk).toBe("true");
    expect(positionOf(walk.container)).toEqual(deskStyle);
  });
});
