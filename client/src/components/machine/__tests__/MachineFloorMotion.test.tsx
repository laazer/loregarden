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

import { HIVE_WALK_OUT_TILES_PER_S, HIVE_WALK_TILES_PER_S } from "../../../lib/hive/speed";

import {
  activeRun,
  activeRuns,
  advanceClockTo,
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
    /**
     * Run every frame scheduled so far, once, at frame time `at` — and move the
     * harness's pinned `Date.now` to the same instant.
     *
     * `lg-hive-office-3540`: a body's position is a function of the injected clock's
     * SCENE time, and this view's provider takes its clock from `Date.now()`, which
     * `floorHarness` pins. A frame pumped without moving that advances no walk, so
     * the walk-dependent cases here (R23-b, R25-b, R25-c) would go red on their
     * harness rather than on their claim. The clock moves HERE and nowhere else, so
     * every test still starts at `NOW` and no assertion in this file changes.
     */
    pump(at = 16) {
      advanceClockTo(at);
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

/**
 * Where a body stands, in TILES, read back off the rendered element.
 *
 * `lg-hive-office-3540`: the floor writes `left`/`top` as a percentage of the map
 * (design D5, an accepted limit against motion_v1), and the map's own size is on the
 * scene as `--hive-map-w`/`--hive-map-h`. Reading tiles rather than percentages is
 * what lets a case compare travel along x against travel along y.
 */
function tileReader(container: HTMLElement): (runId: string) => { x: number; y: number } {
  const scene = floor(container).querySelector<HTMLElement>(
    '[data-testid="machine-floor-scene"]',
  )!;
  const mapW = Number(scene.style.getPropertyValue("--hive-map-w"));
  const mapH = Number(scene.style.getPropertyValue("--hive-map-h"));
  if (!(mapW > 0 && mapH > 0)) throw new Error("the scene carries no --hive-map-w/h");
  return (runId) => {
    const el = characterFor(container, runId);
    return {
      x: (Number.parseFloat(el.style.left) / 100) * mapW,
      y: (Number.parseFloat(el.style.top) / 100) * mapH,
    };
  };
}

function travelled(a: { x: number; y: number }, b: { x: number; y: number }): number {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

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

  it("walks a departed body out at exactly 1.5x the arriving rate (R23-b, spec D-5)", () => {
    // Break-pass for spec D-5. `data-walk-speed` is a static attribute: R23-b reads it
    // and would still pass against a floor that MOVED both bodies at the same rate.
    // Under this change the walk-out rate is no longer a field on the body — it is
    // applied by scaling elapsed scene time inline at the floor's one two-speed call
    // site — so the only honest check is how far each body actually travels.
    //
    // Both bodies move in the SAME frames, driven by the one loop, so the ratio of
    // their displacements is the ratio of their rates whatever the frame series is.
    const frames = captureFrames();
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    // run-1 leaves and run-new arrives on the same poll.
    queue({ activeRuns: [first[0]!, activeRun({ run_id: "run-new", ticket_id: "t-new" })] });
    rerender(undefined as never);

    const tileAt = tileReader(container);

    expect(characterFor(container, "run-new").className).toMatch(/walk-in/);
    expect(characterFor(container, "run-1").className).toMatch(/walk-out/);

    // One settling frame first: the departing body is rendered from `motion.departing`,
    // which is published after the layout effect's paint, so its element has no
    // left/top until a frame has run.
    frames.pump(16);
    const inStart = tileAt("run-new");
    const outStart = tileAt("run-1");

    // A short window on purpose: far enough to measure, short enough that neither
    // body turns a corner, which would make euclidean distance read under arc length.
    for (let n = 2; n <= 9; n += 1) frames.pump(n * 16);

    const inMoved = travelled(inStart, tileAt("run-new"));
    const outMoved = travelled(outStart, tileAt("run-1"));
    expect(inMoved).toBeGreaterThan(0);
    expect(outMoved / inMoved).toBeCloseTo(HIVE_WALK_OUT_TILES_PER_S / HIVE_WALK_TILES_PER_S, 2);
  });

  it("resumes from where it stood when a departing run comes back (R23-b, spec R5 risk 8)", () => {
    // The run came back before its character reached the door. The new walk has to
    // start from WHERE THE BODY STANDS — `retarget(storedSegment, …)` — not from the
    // desk and not from the door. Passing `null` instead of the stored segment, or
    // dropping the ledger entry on the way through, teleports the body, and nothing
    // else in this suite would see it: the class and the final desk are both right.
    const frames = captureFrames();
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    // run-1 leaves, and gets part of the way to the door.
    queue({ activeRuns: [first[0]!] });
    rerender(undefined as never);
    for (let n = 1; n <= 12; n += 1) frames.pump(n * 16);

    const tileAt = tileReader(container);
    // A render at the same instant first, so the two reads below are taken at ONE
    // scene instant. The tiered loop repaints at `selectFrameRate`'s rate, not at
    // every pumped frame, so the DOM trails the clock by up to one repaint interval
    // — and without this the budget below would be measuring that lag rather than
    // the thing the case is about, passing or failing on where the pump count
    // happened to land. A re-render moves no clock: `frames.pump` is the only thing
    // in this file that does.
    rerender(undefined as never);
    const leaving = tileAt("run-1");
    expect(characterFor(container, "run-1").className).toMatch(/walk-out/);

    // It comes back on the next poll, at the same instant.
    queue({ activeRuns: first });
    rerender(undefined as never);
    const returning = tileAt("run-1");

    // No jump: one frame of travel at the FASTER of the two rates is the whole budget.
    const oneFrame = (HIVE_WALK_OUT_TILES_PER_S * 16) / 1000;
    expect(travelled(leaving, returning)).toBeLessThanOrEqual(oneFrame);
    // And it is genuinely out in the room rather than back on its desk already.
    expect(characterFor(container, "run-1").dataset.atDesk).toBe("false");

    // It then walks back to its desk and stops there.
    for (let n = 13; n < 900; n += 1) {
      if (characterFor(container, "run-1").dataset.atDesk === "true") break;
      frames.pump(n * 16);
    }
    expect(characterFor(container, "run-1").dataset.atDesk).toBe("true");
  });

  it("keeps a mid-walk body walking when the feed goes stale (criterion 9)", () => {
    // D7: the dim, the stale badge and the forced "no current activity" are the only
    // stale signals. A read that failed must not freeze the office — a body stopped
    // mid-aisle reads as a crashed animation, not as a stale feed.
    const frames = captureFrames();
    const first = activeRuns(2);
    queue({ activeRuns: first });
    const { container, rerender } = renderFloor();

    const arriving = activeRun({ run_id: "run-new", ticket_id: "t-new" });
    queue({ activeRuns: [...first, arriving] });
    rerender(undefined as never);
    expect(characterFor(container, "run-new").dataset.atDesk).toBe("false");

    // Part-way through the walk the read fails: warm error, so the floor dims.
    for (let n = 1; n <= 4; n += 1) frames.pump(n * 16);
    queue({ error: "boom", activeRuns: [...first, arriving] });
    rerender(undefined as never);
    const scene = floor(container).querySelector<HTMLElement>(
      '[data-testid="machine-floor-scene"]',
    )!;
    expect(scene.className).toMatch(/stale/);

    // The walk carries on to its desk rather than stopping where it stood.
    for (let n = 5; n < 600; n += 1) {
      if (characterFor(container, "run-new").dataset.atDesk === "true") break;
      frames.pump(n * 16);
    }
    expect(characterFor(container, "run-new").dataset.atDesk).toBe("true");
    expect(scene.className).toMatch(/stale/);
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
