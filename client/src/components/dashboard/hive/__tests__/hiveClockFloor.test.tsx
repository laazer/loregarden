import { act, render } from "@testing-library/react";

import { tilePercent } from "../../../../lib/hive/coords";
import { poseAt, retarget } from "../../../../lib/hive/agentMotion";
import { HIVE_WALK_TILES_PER_S } from "../../../../lib/hive/speed";
import { HIVE_FLYER_FADE_MS, hiveScaledMs } from "../../../../lib/hive/speed";
import { buildHiveWorld, type HiveAgentState, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import { wallClock, type Clock } from "../../../../lib/wallClock";
import { HiveClockProvider, useHiveClock } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";
import { POLL_MS } from "../hiveMapText";
import { runBody } from "../../../../test/hiveRunBodies";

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

function travellingAgent(world: HiveWorldModel): HiveAgentState {
  const agent = world.agents.find((a) => a.desk.x !== a.target.x || a.desk.y !== a.target.y);
  if (!agent) throw new Error("fixture has no agent whose target differs from its desk");
  return agent;
}

function agentElement(container: HTMLElement, agent: HiveAgentState): HTMLElement {
  const el = [...container.querySelectorAll<HTMLElement>(".hive-css__agent")].find((node) =>
    node.title.startsWith(`${agent.name} ·`),
  );
  if (!el) throw new Error(`no element for ${agent.name}`);
  return el;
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
  it.failing("AC2: places a walking agent at poseAt(T) with no timers advanced", () => {
    const clock = makeFakeClock(10_000);
    const world = worldWithWalkAndFlight();
    const agent = travellingAgent(world);

    const { container } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    const el = agentElement(container, agent);
    const seg = retarget(null, agent.target, 0, world.layout.walkGrid, agent.desk);
    const expected = tilePercent(
      poseAt(seg, world.layout.errands, agent.desk, agent.motion, 0, agent.id, world.layout.walkGrid).tile,
      world.layout.map,
    );
    expect({ left: el.style.left, top: el.style.top }).toEqual(expected);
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
  it.failing("AC4: unmounting and remounting the floor mid-walk resumes position and bob animation-delay", () => {
    const clock = makeFakeClock(20_000);
    const world = worldWithWalkAndFlight();
    const agent = travellingAgent(world);

    const { container, rerender } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    // Advance mid-walk (500ms) and tick one rAF frame.
    clock.advance(500);
    act(() => {
      jest.advanceTimersByTime(16);
    });

    const elBefore = agentElement(container, agent);
    const avatarBefore = elBefore.querySelector<HTMLElement>(".hive-css__agent-avatar");
    expect(avatarBefore).not.toBeNull();
    const leftBefore = parsePercent(elBefore.style.left);
    const topBefore = parsePercent(elBefore.style.top);
    const delayBefore = parseMs(avatarBefore!.style.animationDelay || "0ms");
    expect(delayBefore).toBeLessThan(0);

    // Unmount ONLY the floor, keeping HiveClockProvider mounted.
    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        {null}
      </HiveClockProvider>,
    );
    expect(container.querySelector(".hive-css")).toBeNull();

    // Remount the floor at the same fake clock instant.
    rerender(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
        <HiveCssFloor model={world} speedMultiplier={1} />
      </HiveClockProvider>,
    );

    const elAfter = agentElement(container, agent);
    const avatarAfter = elAfter.querySelector<HTMLElement>(".hive-css__agent-avatar");
    const leftAfter = parsePercent(elAfter.style.left);
    const topAfter = parsePercent(elAfter.style.top);
    const delayAfter = parseMs(avatarAfter!.style.animationDelay || "0ms");

    const maxTileDelta = HIVE_WALK_TILES_PER_S * 0.016;
    const maxLeftPctDelta = (maxTileDelta / world.layout.map.width) * 100;
    const maxTopPctDelta = (maxTileDelta / world.layout.map.height) * 100;

    expect(Math.abs(leftAfter - leftBefore)).toBeLessThanOrEqual(maxLeftPctDelta);
    expect(Math.abs(topAfter - topBefore)).toBeLessThanOrEqual(maxTopPctDelta);
    expect(Math.abs(delayAfter - delayBefore)).toBeLessThanOrEqual(16);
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
  it.failing("AC7: hidden tab freezes walk across a 5s span and resumes from that spot on unhide", () => {
    let hidden = false;
    const origDesc = Object.getOwnPropertyDescriptor(document, "hidden");
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => hidden,
    });

    try {
      const clock = makeFakeClock(40_000);
      const world = worldWithWalkAndFlight();
      const agent = travellingAgent(world);

      const { container } = render(
        <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-0-runeplace">
          <HiveCssFloor model={world} speedMultiplier={1} />
        </HiveClockProvider>,
      );

      // Walk for 300ms so agent is mid-walk.
      clock.advance(300);
      act(() => {
        jest.advanceTimersByTime(16);
      });
      const el = agentElement(container, agent);
      const posBeforeHide = { left: el.style.left, top: el.style.top };

      // Hide tab and advance clock 5000ms.
      hidden = true;
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      clock.advance(5000);
      act(() => {
        jest.advanceTimersByTime(16);
      });
      expect({ left: el.style.left, top: el.style.top }).toEqual(posBeforeHide);

      // Unhide tab and advance clock 400ms: walk resumes from the frozen spot.
      hidden = false;
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      clock.advance(400);
      act(() => {
        jest.advanceTimersByTime(16);
      });
      expect({ left: el.style.left, top: el.style.top }).not.toEqual(posBeforeHide);
    } finally {
      if (origDesc) {
        Object.defineProperty(document, "hidden", origDesc);
      } else {
        Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
      }
    }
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
