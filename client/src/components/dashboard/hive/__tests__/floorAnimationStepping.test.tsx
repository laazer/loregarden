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
  type FrameCapture,
} from "../../../../test/hiveBundleFixture";
import type { SpriteBundle } from "../../../../lib/hive/spriteBundle/types";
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

/**
 * Criterion 12 (`lg-hive-office-3540`, folded in from `lg-findings-triage-3557`).
 *
 * The rate-0 branch of `useFloorMotion`'s `loop()` runs one settling `step()` —
 * criterion 7's, which clears a finished walk's phase, removes a departed body and
 * forgets its ledger entry — and then calls `stop()`. But `step()` calls
 * `syncDraws()`, which rewrites the very `draws` that `anyStepping()` reads, so the
 * rate the branch parked on was computed from an answer its own settling step then
 * invalidated. The loop must RE-ASK `anyMoving() || anyStepping()` after the
 * settling step rather than park on the stale answer.
 *
 * The asymmetry below is the whole case: the walk must NOT step (so the frame the
 * park is decided on reads `anyStepping() === false`) while the desk pose the body
 * settles into MUST step (so the re-ask has a different answer to give). Note that
 * `bundleWithTyping()` at the top of this file copies `walk` into `typing`, so its
 * per-direction frame coverage is identical to walk's and this asymmetry never
 * appears — a case built on it would pass vacuously against the parked loop.
 */
const EVERY_DIRECTION = ["north", "east", "south", "west"] as const;

function oneFrame(y: number) {
  return [{ rect: { x: 0, y, w: 120, h: 168 }, durationMs: 100 }];
}

function twoFrames(y: number) {
  return [
    { rect: { x: 0, y, w: 120, h: 168 }, durationMs: 100 },
    { rect: { x: 120, y, w: 120, h: 168 }, durationMs: 100 },
  ];
}

function animationOf(name: string, sheetUrl: string, frames: ReturnType<typeof twoFrames>) {
  return {
    name,
    loop: true,
    directions: Object.fromEntries(
      EVERY_DIRECTION.map((direction) => [
        direction,
        { direction, sheetUrl, frames, mirrored: false, source: direction },
      ]),
    ),
  };
}

/**
 * `walk` one frame in EVERY direction, `typing` two frames in every direction.
 *
 * Every direction rather than the one the walk happens to use: which way the body
 * faces when it reaches its desk depends on the layout's last leg, and a fixture
 * that only covered the direction it expected would go quietly vacuous the day the
 * desk row moved.
 */
function bundleWalkStillDeskStepping(): SpriteBundle {
  const bundle = exampleBundle("pam");
  const character = bundle.characters.pam!;
  const sheet = character.animations.walk!.directions.south!.sheetUrl;
  character.animations.walk = animationOf("walk", sheet, oneFrame(168));
  character.animations.typing = animationOf("typing", sheet, twoFrames(168));
  return bundle;
}

/** The same bundle with the desk pose ALSO single-frame: a true rate of 0. */
function bundleWalkStillDeskStill(): SpriteBundle {
  const bundle = bundleWalkStillDeskStepping();
  const character = bundle.characters.pam!;
  const sheet = character.animations.walk!.directions.south!.sheetUrl;
  character.animations.typing = animationOf("typing", sheet, oneFrame(168));
  return bundle;
}

/**
 * A body that is newly SEEN, so it walks in from the door. A body present at the
 * floor's first paint is placed at its desk and never walks, so the walk is built
 * by painting an empty floor first and then the same floor with one body on it.
 *
 * The two models are built once and reused: `useFloorMotion`'s layout effect keys on
 * the `agents` array, and rebuilding it per render would re-run the effect — whose
 * own `wake()` would hand the loop a frame the park under test never asked for.
 */
function walkInFloor(bundle: SpriteBundle, clock: Clock) {
  const empty = world("running", []);
  const peopled = world("running");
  const tree = (model: HiveWorldModel) => (
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="stepping-c12">
      <HiveCssFloor model={model} bundle={bundle} />
    </HiveClockProvider>
  );
  const { container, rerender } = render(tree(empty));
  rerender(tree(peopled));
  return { container, rerender };
}

function agentElement(container: HTMLElement, id = "run-a"): HTMLElement {
  const el = container.querySelector<HTMLElement>(`[data-run-id="${id}"]`);
  if (!el) throw new Error(`no body for ${id}`);
  return el;
}

/**
 * Walk the body to its desk, a tenth of a scene second per pumped frame. Returns the
 * wall clock the pump has reached, so a caller carries on from there rather than
 * handing the loop a timestamp that goes backwards.
 */
function walkToDesk(
  container: HTMLElement,
  clock: ReturnType<typeof manualClock>,
  frames: FrameCapture,
): number {
  let wall = 0;
  for (let n = 0; n < 60; n += 1) {
    if (agentElement(container).getAttribute("data-at-desk") === "true") return wall;
    wall += 100;
    act(() => clock.advance(100));
    act(() => frames.pump(wall));
  }
  return wall;
}

describe("the park re-asks after the settling step (criterion 12)", () => {
  it("keeps stepping the desk pose the settling step resolved, instead of parking on the walk's answer", async () => {
    const bundle = bundleWalkStillDeskStepping();
    // The fixture's own asymmetry, asserted rather than assumed: without it the
    // walk would already be `anyStepping()`, the branch would never see rate 0, and
    // the case would pass against the very loop it exists to fail.
    const character = bundle.characters.pam!;
    for (const direction of EVERY_DIRECTION) {
      expect(character.animations.walk!.directions[direction]!.frames).toHaveLength(1);
      expect(character.animations.typing!.directions[direction]!.frames.length).toBeGreaterThan(1);
    }

    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = walkInFloor(bundle, clock);
    await waitFor(() => expect(frameOf(container)).not.toBeNull(), PROBE_WAIT);

    const wall = walkToDesk(container, clock, frames);
    // The settling step itself (criterion 7), which a "fix" that simply deleted it
    // would red: the walk is over, so the phase is cleared and the body reads as at
    // its desk, drawing the desk pose rather than `walk`.
    expect(agentElement(container).getAttribute("data-at-desk")).toBe("true");
    expect(agentElement(container).getAttribute("data-drawn-animation")).toBe("typing");

    // The loop must still owe a frame. `pending()`, not the spy's call count: the
    // question is whether the loop re-requested after the settling step, and a
    // parked loop has nothing outstanding at all.
    expect(frames.pending()).toBeGreaterThan(0);

    // And the drawn frame must actually keep advancing. The set of frames seen over
    // a whole 200 ms `typing` cycle, not the one it ends on: sampling a single
    // instant could land back on frame 0 on a perfectly stepping build.
    const drawn = new Set<string | null>([frameOf(container)]);
    for (let n = 1; n <= 6; n += 1) {
      act(() => clock.advance(50));
      act(() => frames.pump(wall + 50 * n));
      drawn.add(frameOf(container));
    }
    expect([...drawn].sort()).toEqual(["0", "1"]);
  });

  it("still parks when the re-ask agrees: a single-frame desk pose after the same walk", async () => {
    // The other half, so criterion 12 cannot be satisfied by never parking — which
    // is the ambient loop D6 forbids and what "a true rate of 0 still parks" names.
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = walkInFloor(bundleWalkStillDeskStill(), clock);
    await waitFor(() => expect(frameOf(container)).not.toBeNull(), PROBE_WAIT);

    const wall = walkToDesk(container, clock, frames);
    expect(agentElement(container).getAttribute("data-at-desk")).toBe("true");

    frames.request.mockClear();
    act(() => clock.advance(100));
    act(() => frames.pump(wall + 100));
    act(() => clock.advance(100));
    act(() => frames.pump(wall + 200));
    // One wake to discover there is nothing to do is the ceiling, zero is better.
    expect(frames.request.mock.calls.length).toBeLessThanOrEqual(1);
    expect(frameOf(container)).toBe("0");
  });

  it("parks after a departed body's walk-out, rather than spinning on the draw it left behind", async () => {
    // The mutation criterion 12's own fix creates. The settling step deletes a
    // departing body from `bodies.current` and `anyStepping()` reads
    // `draws.current`, which is keyed by id and NOT emptied by the delete — only by
    // `syncDraws`'s orphan sweep (useFloorMotion.ts:507-512) running afterwards.
    // Today that sweep is unobserved, because the branch parks on the stale answer
    // whatever it says. Once the loop re-asks, an orphan draw with `steps: true` is
    // an answer of "yes, forever": the loop keeps requesting frames for a body that
    // has left, on an empty floor, which is the ambient loop D6 forbids.
    //
    // An ordinary multi-frame `walk`, so the draw the departed body leaves behind
    // would genuinely step if anything still counted it.
    const frames = captureFrames();
    const clock = manualClock(0);
    const peopled = world("running");
    const empty = world("running", []);
    const bundle = bundleWithTyping();
    const tree = (model: HiveWorldModel) => (
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="stepping-c12-out">
        <HiveCssFloor model={model} bundle={bundle} />
      </HiveClockProvider>
    );
    // Present at the first paint, so it is seated rather than walking in.
    const { container, rerender } = render(tree(peopled));
    await waitFor(() => expect(frameOf(container)).not.toBeNull(), PROBE_WAIT);
    // The feed drops the run: the body walks OUT to the door and is then removed.
    rerender(tree(empty));

    let wall = 0;
    for (let n = 0; n < 60; n += 1) {
      if (container.querySelector('[data-run-id="run-a"]') === null) break;
      wall += 100;
      act(() => clock.advance(100));
      act(() => frames.pump(wall));
    }
    // The walk-out really finished and the body really left; without this the park
    // below is "a floor that never started" and proves nothing.
    expect(container.querySelector('[data-run-id="run-a"]')).toBeNull();

    frames.request.mockClear();
    act(() => clock.advance(100));
    act(() => frames.pump(wall + 100));
    act(() => clock.advance(100));
    act(() => frames.pump(wall + 200));
    expect(frames.request.mock.calls.length).toBeLessThanOrEqual(1);
  });
});
