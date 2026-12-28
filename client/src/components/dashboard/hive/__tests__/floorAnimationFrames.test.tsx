/**
 * What is DRAWN: reduced motion (criterion 6, R7/D10), a hidden tab (criterion 7,
 * R7/D11), and the 2px bob that stays on the static branch (D9).
 *
 * Both criteria are one rule rather than two mechanisms: the frame index is a pure
 * function of SCENE time, and `HiveClock.tsx:60-67` already re-rates scene time to 0
 * on `visibilitychange`. Nothing here adds a listener or a piece of state.
 *
 * Every body on the live floor takes the 'keeps its static sprite' branch at this
 * commit (`HIVE_SPRITE_BUNDLE_SOURCE = null` AND `character: null`), so these tests
 * inject the contract example as a prop and give the bodies a character id. That is
 * surface B, and it is the only surface on which a drawn frame is observable before
 * blob-sprite-studio-227 and lg-hive-workplace-74 land (spec R9, R10).
 *
 * Written before the sprite layer exists.
 */

import fs from "node:fs";
import path from "node:path";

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

const BUNDLE = exampleBundle("pam");

/** The sheet probe answers on a microtask; a longer wait only slows a red run. */
const PROBE_WAIT = { timeout: 1_000 };

const realRaf = window.requestAnimationFrame;
const realCancel = window.cancelAnimationFrame;
const realMatchMedia = window.matchMedia;
let restoreProbe: () => void = () => {};

afterEach(() => {
  window.requestAnimationFrame = realRaf;
  window.cancelAnimationFrame = realCancel;
  window.matchMedia = realMatchMedia;
  restoreProbe();
  setHidden(false);
  jest.clearAllMocks();
});

function manualClock(startMs: number): Clock & { advance(ms: number): void } {
  let at = startMs;
  return { now: () => at, advance: (ms: number) => void (at += ms) };
}

function setHidden(hidden: boolean): void {
  Object.defineProperty(document, "hidden", { configurable: true, value: hidden });
}

/**
 * One body at `status`, with a character the injected bundle covers. `worldModel.ts`
 * sets `character: null` on every body deliberately (lg-hive-workplace-74 owns who is
 * who), so a test that wants to observe a drawn frame has to supply one.
 */
function world(status: HiveRunStatus = "running", ids: string[] = ["run-a"]): HiveWorldModel {
  const base = buildHiveWorld(
    ids.map((id) => runBody({ id, status })),
    { skin: "officeplace" },
  );
  return { ...base, agents: base.agents.map((agent) => ({ ...agent, character: "pam" as const })) };
}

function floorTree(model: HiveWorldModel, clock?: Clock) {
  return (
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-cases">
      <HiveCssFloor model={model} bundle={BUNDLE} />
    </HiveClockProvider>
  );
}

function renderFloor(model: HiveWorldModel, clock?: Clock) {
  return render(floorTree(model, clock));
}

function cell(container: HTMLElement): HTMLElement {
  const el = container.querySelector<HTMLElement>('[data-run-id="run-a"] [data-sprite-kind="bundle"]');
  if (!el) throw new Error("the body is not drawing from the bundle");
  return el;
}

describe("prefers-reduced-motion: frame 0 of the MAPPED animation (criterion 6, R7/D10)", () => {
  beforeEach(() => {
    restoreProbe = stubSheetProbe("load");
    mockReducedMotion(true);
  });

  it("schedules zero requestAnimationFrame callbacks at all", async () => {
    // The CALL COUNT, not the pending count: an implementation that requests one
    // frame and cancels it inside the callback leaves nothing pending and has
    // still woken the compositor on a reader who asked it not to.
    const frames = captureFrames();
    const { container } = renderFloor(world("running"));
    await waitFor(() => expect(cell(container).style.backgroundImage).not.toBe(""), PROBE_WAIT);
    expect(frames.request).toHaveBeenCalledTimes(0);
  });

  it("draws a working body at frame 0 of `typing` in its held direction", async () => {
    // Not a universal idle pose: frame 0 of the mapped animation is both the right
    // pose and the right state, and keeps the distinction criterion 2 just built.
    const { container } = renderFloor(world("running"));
    const drawn = cell(container);
    await waitFor(() => expect(drawn.getAttribute("data-sprite-frame")).not.toBeNull(), PROBE_WAIT);
    expect(drawn.getAttribute("data-sprite-frame")).toBe("0");
    expect(drawn.closest("[data-motion-animation]")?.getAttribute("data-motion-animation")).toBe(
      BODY_ANIMATION.working.animation,
    );
    expect(drawn.closest("[data-run-id]")?.getAttribute("data-facing")).toBe("south");
  });

  it("asks for the mapped animation even where the example bundle substitutes it", async () => {
    // The accepted limit (ui-design trap 2): the example has no `typing`, so
    // ANIMATION_FALLBACK draws `idle`. The ASKED-FOR animation is still `typing`
    // and the substitution is reported — a floor that silently asked for `idle`
    // instead would pass a naive 'it drew something' assertion.
    const { container } = renderFloor(world("running"));
    const body = container.querySelector<HTMLElement>('[data-run-id="run-a"]')!;
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).toBe("0"), PROBE_WAIT);
    expect(body.getAttribute("data-motion-animation")).toBe("typing");
    expect(body.getAttribute("data-drawn-animation")).toBe("idle");
  });

  it("keeps each state on its own pose rather than collapsing them", async () => {
    // Mutation guard for D10's rejected answer: holding `idle` for every state
    // passes the frame-0 assertion above and throws the typed table away.
    const waiting = renderFloor(world("awaiting"));
    await waitFor(
      () =>
        expect(
          waiting.container
            .querySelector('[data-run-id="run-a"]')
            ?.getAttribute("data-motion-animation"),
        ).toBe(BODY_ANIMATION.waiting.animation),
      PROBE_WAIT,
    );
    expect(BODY_ANIMATION.waiting.animation).not.toBe(BODY_ANIMATION.working.animation);
  });

  it("draws a body that joins after its sheet was already measured", async () => {
    // Criterion 6 says EVERY body is drawn at frame 0 of its own mapped animation.
    // `syncDraws` only repaints from the probe it schedules, and it schedules none
    // when the sheet is already in the shared cache — which is every body after the
    // first on that sheet. Under reduced motion such a body never walks in, so
    // `anyMoving() || anyStepping()` wakes no loop either, and the only synchronous
    // `paint()` ran one render before `cellRef` handed the cell over.
    const { container, rerender } = renderFloor(world("running", ["run-a"]));
    await waitFor(() => expect(cell(container).style.backgroundImage).not.toBe(""), PROBE_WAIT);

    rerender(floorTree(world("running", ["run-a", "run-b"])));

    await waitFor(() => {
      const joined = container.querySelector<HTMLElement>(
        '[data-run-id="run-b"] [data-sprite-kind="bundle"]',
      );
      expect(joined).not.toBeNull();
      expect(joined!.style.backgroundImage).not.toBe("");
    }, PROBE_WAIT);
  });
});

describe("a hidden tab does not advance a frame (criterion 7, R7/D11)", () => {
  beforeEach(() => {
    restoreProbe = stubSheetProbe("load");
    mockReducedMotion(false);
  });

  it("holds the drawn frame while the document is hidden, however much wall clock passes", async () => {
    const frames = captureFrames();
    const clock = manualClock(10_000);
    const { container } = renderFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).not.toBeNull(), PROBE_WAIT);

    act(() => frames.pump(16));
    const before = cell(container).getAttribute("data-sprite-frame");

    setHidden(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    // Wall clock runs on; scene time does not, because HiveClock re-rated it to 0.
    act(() => clock.advance(60_000));
    act(() => frames.pump(60_016));

    expect(cell(container).getAttribute("data-sprite-frame")).toBe(before);
  });

  it("resumes at the pose its scene time implies rather than restarting the cycle", async () => {
    // Mutation guard: an implementation that re-anchors the cycle to 'now' on
    // return passes the hold test above and restarts every body's walk at frame 0.
    const frames = captureFrames();
    const clock = manualClock(10_000);
    const { container } = renderFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).not.toBeNull(), PROBE_WAIT);

    setHidden(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    act(() => clock.advance(60_000));
    const hiddenFrame = cell(container).getAttribute("data-sprite-frame");

    setHidden(false);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    act(() => frames.pump(60_032));

    // Scene time is where it was when the tab went away, so the pose is too: the
    // hidden interval contributed nothing and the cycle did not reset either.
    expect(cell(container).getAttribute("data-sprite-frame")).toBe(hiddenFrame);
  });

  it("adds no visibilitychange listener of its own (R7, D11)", () => {
    // 'No new listener, no new state' is the decision, and a second listener is
    // exactly how the next person reintroduces the drift this avoids.
    mockReducedMotion(false);
    const spy = jest.spyOn(document, "addEventListener");
    renderFloor(world("running"));
    const added = spy.mock.calls.filter(([type]) => type === "visibilitychange");
    expect(added).toHaveLength(1);
    spy.mockRestore();
  });
});

describe("the 2px bob stays on the static branch (D9)", () => {
  beforeEach(() => {
    restoreProbe = stubSheetProbe("load");
    mockReducedMotion(false);
  });

  /** Walk a newly appeared body in, and return its element while it is walking. */
  function walkingBody(
    container: HTMLElement,
    rerender: (ui: ReturnType<typeof floorTree>) => void,
    next: HiveWorldModel,
    frames: ReturnType<typeof captureFrames>,
  ): HTMLElement {
    act(() => rerender(floorTree(next)));
    for (let n = 0; n < 50; n += 1) {
      const body = container.querySelector<HTMLElement>('[data-run-id="run-b"]');
      if (body?.classList.contains("hive-css__agent--walking")) return body;
      act(() => frames.pump(16 * (n + 1)));
    }
    throw new Error("run-b never walked");
  }

  it("keeps the bob on a walking body with no bundle character", () => {
    // Every live body today: HIVE_SPRITE_BUNDLE_SOURCE is null AND character is
    // null. Removing the bob now would leave the live floor strictly LESS
    // informative than before this ticket, with nothing replacing it.
    const frames = captureFrames();
    const plain = (ids: string[]) =>
      buildHiveWorld(ids.map((id) => runBody({ id })), { skin: "officeplace" });
    const { container, rerender } = renderFloor(plain(["run-a"]));
    const body = walkingBody(container, rerender, plain(["run-a", "run-b"]), frames);

    expect(body.querySelector('[data-sprite-kind="bundle"]')).toBeNull();
    expect(body.classList.contains("hive-css__agent--bundle-frames")).toBe(false);
  });

  it("suppresses the bob only on an element drawing bundle walk frames", async () => {
    // Per element, not per page, and only where bundle frames actually draw: the
    // two stand-ins for a walk cycle must never run at once.
    const frames = captureFrames();
    const { container, rerender } = renderFloor(world("running", ["run-a"]));
    const body = walkingBody(container, rerender, world("running", ["run-a", "run-b"]), frames);

    await waitFor(() =>
      expect(body.querySelector('[data-sprite-kind="bundle"]')).not.toBeNull(),
    PROBE_WAIT,
    );
    expect(body.classList.contains("hive-css__agent--bundle-frames")).toBe(true);
  });

  it("cancels hive-bob under that class in the floor's own stylesheet", () => {
    // The class alone suppresses nothing. Asserted on the CSS text, in the style
    // of hiveActTimers.test.ts, because jsdom computes no animation shorthand.
    const css = fs.readFileSync(path.resolve(__dirname, "../HiveCssFloor.css"), "utf8");
    expect(css).toMatch(/hive-bob/);
    expect(css).toMatch(/hive-css__agent--bundle-frames[\s\S]{0,200}animation:\s*none/);
  });
});

/**
 * The two blocks above observe a `running` body against the VENDORED example, which
 * omits `typing`: the fallback resolves a single-frame `idle`, `BodyDraw.steps` is
 * false, and `data-sprite-frame` is the constant "0" for every scene time, every
 * wall clock and every visibility state. Verified by mutation at 4a562c66d6:
 * hard-wiring the paint's frame index to 0 leaves all ten of them green.
 *
 * So criteria 6 and 7 are re-asserted here on a body whose frame CAN move — the
 * example with `typing` supplied from its two-frame `walk`, the same harness
 * `floorAnimationStepping.test.tsx` uses for exactly this reason.
 */
function steppingBundle() {
  const bundle = exampleBundle("pam");
  const character = bundle.characters.pam!;
  character.animations.typing = { ...character.animations.walk!, name: "typing" };
  return bundle;
}

function steppingFloor(model: HiveWorldModel, clock?: Clock) {
  return render(
    <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-cases">
      <HiveCssFloor model={model} bundle={steppingBundle()} />
    </HiveClockProvider>,
  );
}

describe("criteria 6 and 7 on a body whose frame can actually move", () => {
  beforeEach(() => {
    restoreProbe = stubSheetProbe("load");
  });

  it("holds frame 0 under reduced motion however far scene time runs", async () => {
    mockReducedMotion(true);
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container, rerender } = steppingFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).toBe("0"), PROBE_WAIT);

    // Well past the 100 ms first-frame boundary, and deliberately NOT a whole
    // number of 200 ms cycles: 5_000 would land back on frame 0 by arithmetic and
    // pass against a build that ignored reduced motion here. Then a re-render, so
    // the floor repaints without the loop it is forbidden to schedule.
    act(() => clock.advance(5_100));
    act(() => {
      rerender(
        <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="floor-cases">
          <HiveCssFloor model={world("running", ["run-a", "run-b"])} bundle={steppingBundle()} />
        </HiveClockProvider>,
      );
    });

    expect(frames.request).not.toHaveBeenCalled();
    expect(cell(container).getAttribute("data-sprite-frame")).toBe("0");
  });

  it("advances the drawn frame with scene time, so the hold below means something", async () => {
    mockReducedMotion(false);
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = steppingFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).toBe("0"), PROBE_WAIT);

    act(() => clock.advance(100));
    act(() => frames.pump(100));

    expect(cell(container).getAttribute("data-sprite-frame")).toBe("1");
  });

  it("holds the drawn frame while the tab is hidden, however much wall clock passes", async () => {
    mockReducedMotion(false);
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = steppingFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).toBe("0"), PROBE_WAIT);

    // Step off frame 0 first, so a build that resets to 0 while hidden is caught.
    act(() => clock.advance(100));
    act(() => frames.pump(100));
    const before = cell(container).getAttribute("data-sprite-frame");
    expect(before).toBe("1");

    setHidden(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    act(() => clock.advance(60_000));
    act(() => frames.pump(60_100));

    expect(cell(container).getAttribute("data-sprite-frame")).toBe(before);
  });

  it("resumes at the pose its scene time implies rather than restarting the cycle", async () => {
    mockReducedMotion(false);
    const frames = captureFrames();
    const clock = manualClock(0);
    const { container } = steppingFloor(world("running"), clock);
    await waitFor(() => expect(cell(container).getAttribute("data-sprite-frame")).toBe("0"), PROBE_WAIT);

    act(() => clock.advance(100));
    act(() => frames.pump(100));
    const before = cell(container).getAttribute("data-sprite-frame");

    setHidden(true);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    act(() => clock.advance(60_000));
    setHidden(false);
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    act(() => frames.pump(60_200));

    // The hidden interval contributed no scene time, so the body is still mid-cycle
    // where it was rather than back at frame 0.
    expect(cell(container).getAttribute("data-sprite-frame")).toBe(before);
  });
});
