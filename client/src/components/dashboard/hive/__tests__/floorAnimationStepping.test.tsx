/**
 * Which states actually step on the real floor, and when the loop runs (D5, D6).
 *
 * `selectFrameRate` is pure and cheap to get right; the WIRING is where D6's guard
 * breaks. These tests drive the real `useFloorMotion` through the real
 * `HiveCssFloor` with the contract example injected, so nothing between the
 * decision and the drawn frame is mocked away.
 *
 * Written before the sprite layer exists.
 */

import { act, render, waitFor } from "@testing-library/react";

import { BODY_ANIMATION } from "../../../../lib/hive/bodyAnimation";
import type { HiveRunStatus } from "../../../../lib/hive/runBodies";
import { buildHiveWorld, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import { runBody } from "../../../../test/hiveRunBodies";
import {
  captureFrames,
  exampleBundle,
  mockReducedMotion,
  stubSheetProbe,
} from "../../../../test/hiveBundleFixture";
import { HiveClockProvider } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";
import type { Clock } from "../../../../lib/wallClock";

/**
 * The example bundle with `typing` SUPPLIED, so a working body resolves to a
 * two-frame animation. The vendored example omits `typing` on purpose and that
 * single-frame fallback is what D6's guard exists for — tested separately below.
 */
function bundleWithTyping() {
  const bundle = exampleBundle("pam");
  const character = bundle.characters.pam!;
  character.animations.typing = {
    ...character.animations.walk!,
    name: "typing",
  };
  return bundle;
}

/** The sheet probe answers on a microtask; a longer wait only slows a red run. */
const PROBE_WAIT = { timeout: 1_000 };

const realRaf = window.requestAnimationFrame;
const realCancel = window.cancelAnimationFrame;
const realMatchMedia = window.matchMedia;
let restoreProbe: () => void = () => {};

beforeEach(() => {
  restoreProbe = stubSheetProbe("load");
  mockReducedMotion(false);
});

afterEach(() => {
  window.requestAnimationFrame = realRaf;
  window.cancelAnimationFrame = realCancel;
  window.matchMedia = realMatchMedia;
  restoreProbe();
  jest.clearAllMocks();
});

function world(status: HiveRunStatus, ids = ["run-a"]): HiveWorldModel {
  const base = buildHiveWorld(
    ids.map((id) => runBody({ id, status })),
    { skin: "officeplace" },
  );
  return { ...base, agents: base.agents.map((agent) => ({ ...agent, character: "pam" as const })) };
}

function manualClock(startMs: number): Clock & { advance(ms: number): void } {
  let at = startMs;
  return { now: () => at, advance: (ms: number) => void (at += ms) };
}

function renderFloor(model: HiveWorldModel, bundle = bundleWithTyping(), clock?: Clock) {
  return render(
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="stepping">
      <HiveCssFloor model={model} bundle={bundle} />
    </HiveClockProvider>,
  );
}

function frameOf(container: HTMLElement, id = "run-a"): string | null {
  return (
    container
      .querySelector(`[data-run-id="${id}"] [data-sprite-kind="bundle"]`)
      ?.getAttribute("data-sprite-frame") ?? null
  );
}

describe("a working body steps its desk pose (D5)", () => {
  it("advances its drawn frame as scene time passes", async () => {
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = renderFloor(world("running"), bundleWithTyping(), clock);
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);

    // Past the first frame boundary of a two-frame cycle. 100 ms, not a round 400:
    // `typing` keeps the artist's authored durations (D7 re-times `walk` alone), and
    // the example authors 100/100, so 400 ms is exactly two cycles and lands back on
    // frame 0 — a sample that would read as a frozen body whatever the code did.
    act(() => clock.advance(100));
    act(() => frames.pump(100));

    expect(frameOf(container)).not.toBe("0");
  });

  it("wakes the loop for a stepping body that is not walking anywhere (D6)", async () => {
    // `anyMoving` is false — the body is at its desk — so an implementation that
    // never extended the tier's inputs leaves this frozen.
    const frames = captureFrames();
    const { container } = renderFloor(world("running"));
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);
    expect(frames.request).toHaveBeenCalled();
  });
});

describe("four states hold frame 0 instead of stepping (D5)", () => {
  const HOLDING: [HiveRunStatus, keyof typeof BODY_ANIMATION][] = [
    ["awaiting", "waiting"],
    ["blocked", "waiting"],
    ["finished", "success"],
    ["wont_do", "ghost"],
    ["pending", "idle"],
  ];

  it.each(HOLDING)("%s holds frame 0 of its %s pose however long passes", async (status) => {
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = renderFloor(world(status), bundleWithTyping(), clock);
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);

    act(() => clock.advance(10_000));
    act(() => frames.pump(10_000));

    // Mutation guard: widening stepping back to the plan's idle/working/waiting
    // three, or dropping the per-state check and stepping everything, fails here.
    expect(frameOf(container)).toBe("0");
  });

  it("parks the loop with nothing stepping and nothing walking (D6)", async () => {
    const frames = captureFrames();
    const { container } = renderFloor(world("awaiting"));
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);
    frames.request.mockClear();
    act(() => frames.pump(16));
    act(() => frames.pump(32));
    // The loop may wake once to discover there is nothing to do; it must not
    // re-request forever. One extra request is the ceiling, zero is better.
    expect(frames.request.mock.calls.length).toBeLessThanOrEqual(1);
  });
});

describe("the more-than-one-frame guard (D6, R6)", () => {
  it("schedules no frames for a stepping body whose animation resolved to one frame", async () => {
    // The vendored example omits `typing`, so ANIMATION_FALLBACK sends a working
    // body to `idle`, whose north and south are ONE frame. The plan's unguarded
    // loop would spin at 15 fps with nothing on screen changing, for 52.1% of
    // wall clock. This is the measurement D6 is made of.
    const frames = captureFrames();
    const { container } = renderFloor(world("running"), exampleBundle("pam"));
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);

    const resolved = container
      .querySelector('[data-run-id="run-a"]')
      ?.getAttribute("data-drawn-animation");
    expect(resolved).toBe("idle");

    frames.request.mockClear();
    act(() => frames.pump(16));
    act(() => frames.pump(32));
    expect(frames.request.mock.calls.length).toBeLessThanOrEqual(1);
    expect(frameOf(container)).toBe("0");
  });

  it("still steps the same body once its animation has more than one frame", async () => {
    // The other half, so the guard cannot be satisfied by never stepping at all.
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = renderFloor(world("running"), bundleWithTyping(), clock);
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);
    // 100 ms for the same reason as above: 400 is a whole number of the example's
    // authored 200 ms `typing` cycles and reads as frame 0 on any correct build.
    act(() => clock.advance(100));
    act(() => frames.pump(100));
    expect(frameOf(container)).not.toBe("0");
  });
});

describe("the floor renders no React tree per frame (R6, risks)", () => {
  it("writes the crop imperatively, counting renders rather than trusting the style", async () => {
    // A render counter, not 'the cell's style changed': the latter passes against
    // an implementation that re-renders every body at 15 fps, which is exactly the
    // cost lg-hive-workplace-900 removed.
    const frames = captureFrames();
    const clock = manualClock(0);
    let renders = 0;
    function Counting({ model }: { model: HiveWorldModel }) {
      renders += 1;
      return <HiveCssFloor model={model} bundle={bundleWithTyping()} />;
    }
    const { container } = render(
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="stepping">
        <Counting model={world("running")} />
      </HiveClockProvider>,
    );
    await waitFor(() => expect(frameOf(container)).toBe("0"), PROBE_WAIT);
    const before = renders;

    // Every frame the cell drew along the way, not the one it happens to be on at
    // the end: the twenty steps land on scene time 2000 ms, a whole number of the
    // example's 200 ms `typing` cycles, so the final sample is frame 0 on a build
    // that stepped perfectly. What the case is about is that the frames moved at
    // all WITHOUT a React render, so the set of frames seen is the observable.
    const drawn = new Set<string | null>([frameOf(container)]);
    for (let n = 1; n <= 20; n += 1) {
      act(() => clock.advance(100));
      act(() => frames.pump(100 * n));
      drawn.add(frameOf(container));
    }

    expect([...drawn].sort()).toEqual(["0", "1"]);
    expect(renders).toBe(before);
  });
});
