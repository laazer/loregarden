/**
 * Motion shows a state change, there is one loop for the whole floor, and the
 * cost is on the debug seam.
 *
 * `lg-hive-workplace-900`, requirements **R23**–**R26**. Three animations,
 * each named by the state change it shows: a run started, a run ended, a run is
 * working. Nothing else — the errand machine, the wandering and the badge pulse
 * show no state change and `lg-hive-workplace-901` owns the ones that do.
 *
 * Written before the view exists.
 */

import { act } from "@testing-library/react";

import {
  activeRun,
  activeRuns,
  characterFor,
  characters,
  floor,
  queue,
  renderFloor,
  ago,
} from "./floorHarness";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

const REDUCE = "(prefers-reduced-motion: reduce)";

/** A matchMedia whose reduced-motion answer the test sets. */
function mockReducedMotion(reduced: boolean) {
  window.matchMedia = jest.fn((query: string) => ({
    matches: query === REDUCE && reduced,
    media: query,
    onchange: null,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    addListener: jest.fn(),
    removeListener: jest.fn(),
    dispatchEvent: jest.fn(),
  })) as unknown as typeof window.matchMedia;
}

/** rAF under the test's control: nothing runs unless the test pumps it. */
function captureFrames() {
  const callbacks: FrameRequestCallback[] = [];
  const request = jest.fn((cb: FrameRequestCallback) => {
    callbacks.push(cb);
    return callbacks.length;
  });
  const cancel = jest.fn();
  window.requestAnimationFrame = request as unknown as typeof window.requestAnimationFrame;
  window.cancelAnimationFrame = cancel as unknown as typeof window.cancelAnimationFrame;
  return {
    request,
    cancel,
    /** Run every frame scheduled so far, once. */
    pump(at = 16) {
      const pending = callbacks.splice(0, callbacks.length);
      act(() => {
        for (const cb of pending) cb(at);
      });
    },
    pending: () => callbacks.length,
  };
}

const realRaf = window.requestAnimationFrame;
const realCancel = window.cancelAnimationFrame;
const realMatchMedia = window.matchMedia;

afterEach(() => {
  window.requestAnimationFrame = realRaf;
  window.cancelAnimationFrame = realCancel;
  window.matchMedia = realMatchMedia;
  jest.clearAllMocks();
});

describe("motion shows a state change (R23)", () => {
  beforeEach(() => mockReducedMotion(false));

  it("walks a newly-seen run in, and nobody else (R23-a)", () => {
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    queue({ activeRuns: [...first, activeRun({ run_id: "run-new", ticket_id: "t-new" })] });
    rerender(undefined as never);

    expect(characterFor(container, "run-new").className).toMatch(/walking|walk-in/);
    expect(characterFor(container, "run-0").className).not.toMatch(/walking|walk-in/);
    expect(characterFor(container, "run-1").className).not.toMatch(/walking|walk-in/);
  });

  it("walks a departed run out faster, then removes it (R23-b)", () => {
    const frames = captureFrames();
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    queue({ activeRuns: [first[0]!] });
    rerender(undefined as never);

    const leaving = characterFor(container, "run-1");
    expect(leaving.className).toMatch(/walking|walk-out/);
    const outSpeed = Number(leaving.dataset.walkSpeed);
    const inSpeed = Number(characterFor(container, "run-0").dataset.walkInSpeed ?? "1");
    expect(outSpeed).toBeGreaterThan(inSpeed);

    // Let the walk finish; the body is then gone, not left standing at the door.
    for (let n = 0; n < 200; n += 1) frames.pump(n * 16);
    expect(characters(container).some((c) => c.dataset.runId === "run-1")).toBe(false);
  });

  it("runs the working pose only while running and live (R23-c)", () => {
    queue({
      activeRuns: [activeRun({ run_id: "r", ticket_id: "t", status: "running",
        last_seen_at: ago(10_000) })],
    });
    const { container, rerender } = renderFloor();
    expect(characterFor(container, "r").className).toMatch(/working/);

    for (const next of [
      activeRun({ run_id: "r", ticket_id: "t", status: "running", last_seen_at: ago(600_000) }),
      activeRun({ run_id: "r", ticket_id: "t", status: "succeeded", last_seen_at: ago(10_000) }),
      activeRun({ run_id: "r", ticket_id: "t", status: "huh", last_seen_at: null }),
    ]) {
      queue({ activeRuns: [next] });
      rerender(undefined as never);
      expect(characterFor(container, "r").className).not.toMatch(/working/);
    }
  });

  it("draws no errand, wander target or pulse (R23-d)", () => {
    queue({ activeRuns: activeRuns(6) });
    const { container } = renderFloor();

    const view = floor(container);
    expect(view.querySelector("[data-errand]")).toBeNull();
    expect(view.querySelector("[data-wander-target]")).toBeNull();
    expect(view.querySelector('[class*="pulse"]')).toBeNull();
  });
});

describe("under reduced motion there is no loop at all (R24)", () => {
  beforeEach(() => mockReducedMotion(true));

  it("schedules zero frames for 12 runs (R24-a)", () => {
    const frames = captureFrames();
    queue({ activeRuns: activeRuns(12) });
    renderFloor();

    expect(frames.request).toHaveBeenCalledTimes(0);
  });

  it("places every character on its desk tile (R24-b)", () => {
    captureFrames();
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    for (const character of characters(container)) {
      expect(character.dataset.atDesk).toBe("true");
    }
  });

  it("produces no walk when a run is added or removed (R24-c)", () => {
    const frames = captureFrames();
    const first = activeRuns(3);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    queue({
      activeRuns: [first[0]!, first[1]!, activeRun({ run_id: "run-new", ticket_id: "t-new" })],
    });
    rerender(undefined as never);

    expect(frames.request).toHaveBeenCalledTimes(0);
    for (const character of characters(container)) {
      expect(character.className).not.toMatch(/walking|walk-in|walk-out/);
      expect(character.dataset.atDesk).toBe("true");
    }
  });
});

describe("one tiered loop for the whole floor (R25)", () => {
  beforeEach(() => mockReducedMotion(false));

  it("schedules one rAF chain, not twelve (R25-d)", () => {
    // Twelve bodies walking in at once, which is what R25-d is about: a chain per
    // body would schedule twelve. The first paint is NOT the case to ask on —
    // bodies placed at their desks have nothing for a frame to recompute, and
    // lg-hive-office-2783 stopped waking for it at all (the floor used to spend one
    // frame discovering that on every poll that added a run).
    const frames = captureFrames();
    const all = activeRuns(12);
    queue({ activeRuns: all.slice(0, 11) });
    const { rerender } = renderFloor();
    expect(frames.pending()).toBe(0);

    queue({ activeRuns: all });
    rerender(undefined as never);

    expect(frames.pending()).toBe(1);
  });

  it("parks once nothing is moving, cancelling the frame (R25-b)", () => {
    // A body has to walk before there is a frame to cancel. On the first paint the
    // floor now schedules none at all (lg-hive-office-2783: bodies placed at their
    // desks have nothing for a frame to recompute, asserted directly in
    // floorBodyFacing.test.tsx), so the park is observed after a real walk-in.
    const frames = captureFrames();
    const first = activeRuns(1);
    queue({ activeRuns: first });
    const { rerender } = renderFloor();
    queue({ activeRuns: [...first, activeRun({ run_id: "run-new", ticket_id: "t-new" })] });
    rerender(undefined as never);
    expect(frames.pending()).toBe(1);

    // Pumped until it parks rather than a fixed count: the loop steps the simulation
    // once per 1000/15 ms of frame time, so a door-to-desk walk takes several times
    // more frames than tiles and a hard-coded number is a guess about the layout.
    let pumped = 0;
    while (frames.pending() > 0 && pumped < 4000) {
      pumped += 1;
      frames.pump(pumped * 16);
    }

    expect(frames.cancel).toHaveBeenCalled();
    expect(frames.pending()).toBe(0);
  });

  it("restarts on a data change after parking (R25-c)", () => {
    const frames = captureFrames();
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { rerender } = renderFloor();
    for (let n = 0; n < 400; n += 1) frames.pump(n * 16);
    expect(frames.pending()).toBe(0);

    queue({ activeRuns: [...first, activeRun({ run_id: "run-new", ticket_id: "t-new" })] });
    rerender(undefined as never);

    expect(frames.pending()).toBe(1);
  });

  it("restarts on a pointer-down after parking (R25-c)", () => {
    const frames = captureFrames();
    queue({ activeRuns: activeRuns(2) });
    const { container } = renderFloor();
    for (let n = 0; n < 400; n += 1) frames.pump(n * 16);
    expect(frames.pending()).toBe(0);

    act(() => {
      floor(container)
        .querySelector('[data-testid="machine-floor-scene"]')!
        .dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
    });

    expect(frames.pending()).toBe(1);
  });
});

describe("the cost is on the existing debug seam (R26)", () => {
  const READINGS = ["tier", "frame-p50", "frame-p95", "bodies", "desks", "repositioned"];

  beforeEach(() => mockReducedMotion(false));

  it("shows all six readings with ?hiveDebug, each labelled (R26-a)", () => {
    window.history.pushState({}, "", "/machine/floor?hiveDebug");
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const shown = [
      ...floor(container).querySelectorAll<HTMLElement>('[data-testid="hive-debug-reading"]'),
    ];
    expect(shown.map((el) => el.dataset.reading).sort()).toEqual([...READINGS].sort());
    for (const reading of shown) {
      expect((reading.textContent ?? "").trim()).not.toBe("");
    }
    window.history.pushState({}, "", "/machine/floor");
  });

  it("shows none of them without it (R26-a)", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    expect(floor(container).querySelectorAll('[data-testid="hive-debug-reading"]'))
      .toHaveLength(0);
  });

  it("does not sample frame times with the overlay off (R26-b)", () => {
    // The counters cost nothing when the overlay is off, which is always.
    const frames = captureFrames();
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();
    for (let n = 0; n < 60; n += 1) frames.pump(n * 16);

    const scene = floor(container).querySelector<HTMLElement>(
      '[data-testid="machine-floor-scene"]',
    )!;
    expect(scene.dataset.frameSamples).toBeUndefined();
  });
});
