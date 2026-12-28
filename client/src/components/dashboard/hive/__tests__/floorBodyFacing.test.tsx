/**
 * The HOLD half of criterion 1: facing is held unchanged when the body stops.
 *
 * `facingFor` is pure and cannot hold anything, so the hold is the caller's —
 * `useFloorMotion` sets `body.facing = facingFor(...) ?? body.facing` inside the
 * step it already runs (spec R1). A body that walked east stands facing east and
 * never resets to a default.
 *
 * Written before the facing seam exists.
 */

import type { ReactNode } from "react";

import { act, render } from "@testing-library/react";

import { HIVE_INITIAL_FACING } from "../../../../lib/hive/bodyAnimation";
import { buildHiveWorld, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import { runBody } from "../../../../test/hiveRunBodies";
import { captureFrames, mockReducedMotion, type FrameCapture } from "../../../../test/hiveBundleFixture";
import { HiveClockHarness, manualClock } from "../../../../test/hiveClockHarness";
import { HiveCssFloor } from "../HiveCssFloor";

const realRaf = window.requestAnimationFrame;
const realCancel = window.cancelAnimationFrame;
const realMatchMedia = window.matchMedia;

afterEach(() => {
  window.requestAnimationFrame = realRaf;
  window.cancelAnimationFrame = realCancel;
  window.matchMedia = realMatchMedia;
  jest.clearAllMocks();
});

/**
 * Scene time this file moves by hand.
 *
 * `lg-hive-office-3540`: a body's position becomes a function of the injected clock's
 * scene time, so a pumped frame that does not also move the clock advances no walk.
 * This file used to mount `HiveClockHarness` with no clock at all, taking the default
 * wall clock — and the whole suite runs in well under the 2.2 s of scene time a
 * door-to-desk walk needs, so its walk would never finish. The diff here is confined
 * to the setup and the pump; no `expect(...)` moved (criterion 5).
 */
let clock = manualClock(0);

function Wrapper({ children }: { children?: ReactNode }) {
  return <HiveClockHarness clock={clock}>{children}</HiveClockHarness>;
}

/** One frame, with scene time moved to the same instant the frame claims. */
function stepFrame(frames: FrameCapture, atMs: number): void {
  clock.set(atMs);
  act(() => frames.pump(atMs));
}

function world(ids: string[]): HiveWorldModel {
  return buildHiveWorld(
    ids.map((id) => runBody({ id, agentId: "backend_implementer" })),
    { skin: "officeplace" },
  );
}

function bodyEl(container: HTMLElement, id: string): HTMLElement {
  const el = container.querySelector<HTMLElement>(`[data-run-id="${id}"]`);
  if (!el) throw new Error(`no body for ${id}`);
  return el;
}

/** Every body's facing, as the floor publishes it onto the element. */
function facingOf(container: HTMLElement, id: string): string | null {
  return bodyEl(container, id).getAttribute("data-facing");
}

describe("the floor publishes and holds a facing (criterion 1, R1)", () => {
  beforeEach(() => {
    mockReducedMotion(false);
    clock = manualClock(0);
  });

  it("starts a body that has never walked at the initial facing", () => {
    // First paint places bodies at their desks without a walk-in, so nothing has a
    // path delta yet and the fallback direction is what the bundle can draw.
    const frames = captureFrames();
    const { container } = render(<HiveCssFloor model={world(["run-a"])} />, {
      wrapper: Wrapper,
    });
    expect(frames.request).toHaveBeenCalledTimes(0);
    expect(facingOf(container, "run-a")).toBe(HIVE_INITIAL_FACING);
  });

  it("faces the way it is walking, then HOLDS that facing once it arrives", () => {
    const frames = captureFrames();
    const { container, rerender } = render(<HiveCssFloor model={world(["run-a"])} />, {
      wrapper: Wrapper,
    });

    // A second body appears after first paint, so it walks in from the door.
    act(() => {
      rerender(<HiveCssFloor model={world(["run-a", "run-b"])} />);
    });

    // The facing on the LAST frame of the walk, which is the one stopping must not
    // change. Not the first: the door-to-desk path turns, and R1 makes facing a pure
    // function of the path delta, so a facing that never changed across a multi-leg
    // walk would be the defect rather than the proof. That the four deltas each map
    // to their own direction is `bodyFacing.test.ts`'s, on the pure function.
    let lastWalking: string | null = null;
    for (let n = 0; n < 800; n += 1) {
      if (bodyEl(container, "run-b").getAttribute("data-at-desk") === "true") break;
      lastWalking = facingOf(container, "run-b") ?? lastWalking;
      stepFrame(frames, 16 * (n + 1));
    }
    expect(lastWalking).not.toBeNull();
    expect(["north", "east", "south", "west"]).toContain(lastWalking);
    expect(bodyEl(container, "run-b").getAttribute("data-at-desk")).toBe("true");

    // The criterion: the published facing is UNCHANGED by stopping. A default at the
    // hold site, or a facing recomputed from a zero delta, resets it here.
    const stoppedFacing = facingOf(container, "run-b");
    expect(stoppedFacing).toBe(lastWalking);

    // And it stays held across further frames with nothing moving.
    stepFrame(frames, 99_999);
    expect(facingOf(container, "run-b")).toBe(stoppedFacing);
  });

  it("holds the facing across a re-render that changes nothing about the body", () => {
    // A React render is not a path delta. An implementation that derived facing
    // during render from `agent.desk` vs `agent.target` would reset here.
    const frames = captureFrames();
    const model = world(["run-a"]);
    const { container, rerender } = render(<HiveCssFloor model={model} />, {
      wrapper: Wrapper,
    });
    stepFrame(frames, 16);
    const before = facingOf(container, "run-a");
    // Weakness this guard closes: without it the whole case is `null === null`,
    // which passes against a floor that publishes no facing at all. The
    // before-and-after comparison below only means something once there IS one.
    expect(before).not.toBeNull();
    act(() => {
      rerender(<HiveCssFloor model={{ ...model, agents: [...model.agents] }} />);
    });
    expect(facingOf(container, "run-a")).toBe(before);
  });

  it("publishes facing with the same changed-only discipline as phases (R1)", () => {
    // A body walking the same way must cause no React render. Measured by counting
    // renders rather than by asserting a style changed: the latter passes against
    // an implementation that re-renders the whole floor every frame.
    const frames = captureFrames();
    let renders = 0;
    function Counting({ model }: { model: HiveWorldModel }) {
      renders += 1;
      return <HiveCssFloor model={model} />;
    }
    render(<Counting model={world(["run-a"])} />, { wrapper: Wrapper });
    const after = renders;
    stepFrame(frames, 16);
    stepFrame(frames, 32);
    stepFrame(frames, 48);
    expect(renders).toBe(after);
  });

  it("criterion 6: publishes the same facing sequence at 16ms and at 64ms per pump", () => {
    // The same walk, over the same scene-time span, at two frame rates. Facing is
    // derived from the walk's tile-to-tile LEG; an implementation that recovered it
    // by differencing two fractional poses would be right most of the time and wrong
    // exactly at a leg boundary and at a low tier — which the cases above cannot see,
    // because they pump at one interval only (lg-hive-office-3540, spec C-7).
    const walkAt = (intervalMs: number): { sequence: string[]; held: string | null } => {
      clock = manualClock(0);
      const frames = captureFrames();
      const { container, rerender, unmount } = render(<HiveCssFloor model={world(["run-a"])} />, {
        wrapper: Wrapper,
      });
      act(() => {
        rerender(<HiveCssFloor model={world(["run-a", "run-b"])} />);
      });

      const sequence: string[] = [];
      const record = () => {
        const facing = facingOf(container, "run-b");
        if (facing && sequence[sequence.length - 1] !== facing) sequence.push(facing);
      };
      record();

      let at = 0;
      for (let n = 0; n < 2000; n += 1) {
        if (bodyEl(container, "run-b").getAttribute("data-at-desk") === "true") break;
        at += intervalMs;
        stepFrame(frames, at);
        record();
      }
      expect(bodyEl(container, "run-b").getAttribute("data-at-desk")).toBe("true");
      const held = facingOf(container, "run-b");
      unmount();
      return { sequence, held };
    };

    const fine = walkAt(16);
    const coarse = walkAt(64);

    // The door-to-desk path turns, so a single-element sequence would mean the walk
    // never progressed and the comparison below is vacuous.
    expect(fine.sequence.length).toBeGreaterThan(1);
    expect(coarse.sequence).toEqual(fine.sequence);
    expect(coarse.held).toBe(fine.held);
    expect(coarse.held).toBe(fine.sequence[fine.sequence.length - 1]);
  });

  it("announces nothing about direction in any accessible name (D12)", () => {
    // floorText.ts STATUS_WORD already carries the state in words, so the
    // animation is a redundant encoding. 'Facing east' on thirteen bodies is
    // noise, and a direction in the name would be read aloud on every one.
    const { container } = render(<HiveCssFloor model={world(["run-a"])} />, {
      wrapper: Wrapper,
    });
    const label = bodyEl(container, "run-a").getAttribute("aria-label") ?? "";
    for (const word of ["north", "east", "south", "west", "facing"]) {
      expect(label.toLowerCase()).not.toContain(word);
    }
  });
});
