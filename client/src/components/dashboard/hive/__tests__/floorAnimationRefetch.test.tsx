/**
 * A data refetch restarts no animation and moves no character (criterion 4, R8).
 *
 * 'Refresh' means a REFETCH, not a browser reload: a reload resets
 * `HiveClockProvider`'s `SceneTimeline` and nothing can survive it, so the other
 * reading would be a criterion no implementation could meet (spec R8, settled).
 * The observable is an equal-but-not-referentially-identical agents array.
 *
 * The machinery that makes this true already exists — bodies keyed by run id,
 * phases published only when changed, the clock ledger outliving the floor beneath
 * it (lg-hive-office-2869). What this suite pins is that the NEW work does not
 * break it, which is why the assertions are on referential identity rather than on
 * 'it looks the same': a floor that recomputed everything to the same values would
 * pass the second and fail the criterion.
 */

import { act, render, waitFor } from "@testing-library/react";

import { buildHiveWorld, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import type { HiveRunStatus } from "../../../../lib/hive/runBodies";
import { runBody } from "../../../../test/hiveRunBodies";
import {
  captureFrames,
  exampleBundle,
  mockReducedMotion,
  stubSheetProbe,
} from "../../../../test/hiveBundleFixture";
import { HiveClockProvider, useHiveClock } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";
import { useFloorMotion } from "../useFloorMotion";
import type { HiveAgentState } from "../../../../lib/hive/worldModel";
import type { Clock } from "../../../../lib/wallClock";

const BUNDLE = exampleBundle("pam");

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

function world(ids: string[], status: HiveRunStatus = "running"): HiveWorldModel {
  const base = buildHiveWorld(
    ids.map((id) => runBody({ id, status })),
    { skin: "officeplace" },
  );
  return { ...base, agents: base.agents.map((agent) => ({ ...agent, character: "pam" as const })) };
}

/** What a refetch returns: equal in every field, identical in no reference. */
function refetched(model: HiveWorldModel): HiveWorldModel {
  const agents = model.agents.map((agent) => JSON.parse(JSON.stringify(agent)) as HiveAgentState);
  return { ...model, agents };
}

interface Snapshot {
  left: string;
  top: string;
  frame: string | null;
  position: string;
  image: string;
}

function snapshot(container: HTMLElement): Record<string, Snapshot> {
  const out: Record<string, Snapshot> = {};
  for (const body of container.querySelectorAll<HTMLElement>("[data-run-id]")) {
    const cell = body.querySelector<HTMLElement>('[data-sprite-kind="bundle"]');
    out[body.getAttribute("data-run-id")!] = {
      left: body.style.left,
      top: body.style.top,
      frame: cell?.getAttribute("data-sprite-frame") ?? null,
      position: cell?.style.backgroundPosition ?? "",
      image: cell?.style.backgroundImage ?? "",
    };
  }
  return out;
}

describe("an equal-but-not-identical runs array changes nothing (criterion 4, R8)", () => {
  it("moves no body and changes no drawn frame", async () => {
    const frames = captureFrames();
    const model = world(["run-a", "run-b", "run-c"]);
    const { container, rerender } = render(
      <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
        <HiveCssFloor model={model} bundle={BUNDLE} />
      </HiveClockProvider>,
    );
    await waitFor(() => expect(snapshot(container)["run-a"]!.frame).not.toBeNull(), PROBE_WAIT);
    act(() => frames.pump(16));
    const before = snapshot(container);

    const copy = refetched(model);
    // The premise of the test: a real refetch, not the same object handed back.
    expect(copy.agents).not.toBe(model.agents);
    expect(copy.agents[0]).not.toBe(model.agents[0]);
    expect(copy.agents.map((a) => a.id)).toEqual(model.agents.map((a) => a.id));

    act(() => {
      rerender(
        <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
          <HiveCssFloor model={copy} bundle={BUNDLE} />
        </HiveClockProvider>,
      );
    });

    expect(snapshot(container)).toEqual(before);
  });

  it("wakes no loop, because a refetch is not a state change", async () => {
    // Mutation guard: an implementation that calls `wake()` on every agents-array
    // identity change passes the snapshot test above (the first frame recomputes
    // the same values) and spins the loop on every poll for the rest of the day.
    const frames = captureFrames();
    const model = world(["run-a"]);
    const tree = (m: HiveWorldModel) => (
      <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
        <HiveCssFloor model={m} bundle={BUNDLE} />
      </HiveClockProvider>
    );
    const { container, rerender } = render(tree(model));
    // The premise: there IS a bundle body here. Without this the assertion below
    // is true of a floor that draws nothing at all.
    await waitFor(() => expect(snapshot(container)["run-a"]!.frame).not.toBeNull(), PROBE_WAIT);
    frames.request.mockClear();
    act(() => {
      rerender(tree(refetched(model)));
    });
    expect(frames.request).toHaveBeenCalledTimes(0);
  });

  it("does not restart a running cycle: scene time, not render time, chooses the frame", async () => {
    // A cycle re-anchored on render looks identical at the instant of the refetch
    // and is wrong one frame later. Pump past the refetch and compare against the
    // frame the UNINTERRUPTED floor is on at the same scene time.
    const frames = captureFrames();
    const model = world(["run-a"]);
    const tree = (m: HiveWorldModel) => (
      <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
        <HiveCssFloor model={m} bundle={BUNDLE} />
      </HiveClockProvider>
    );
    const quiet = render(tree(model));
    const refetching = render(tree(model));
    await waitFor(() => expect(snapshot(quiet.container)["run-a"]!.frame).not.toBeNull(), PROBE_WAIT);

    act(() => frames.pump(16));
    act(() => {
      refetching.rerender(tree(refetched(model)));
    });
    act(() => frames.pump(320));

    expect(snapshot(refetching.container)["run-a"]!.frame).toBe(
      snapshot(quiet.container)["run-a"]!.frame,
    );
  });
});

describe("the published phases and facing survive a refetch by IDENTITY (R8)", () => {
  function Probe({
    agents,
    layout,
    onPublish,
  }: {
    agents: readonly HiveAgentState[];
    layout: HiveWorldModel["layout"];
    onPublish: (published: { phases: unknown; facing: unknown }) => void;
  }) {
    // `lg-hive-office-3540`: the hook takes the whole clock, not an optional
    // `sceneNow` — the walks live in its ledger. This Probe already renders inside
    // `HiveClockProvider`, so the migration is the one line.
    const motion = useFloorMotion({
      agents,
      layout,
      reducedMotion: false,
      debug: false,
      clock: useHiveClock(),
    });
    onPublish({ phases: motion.phases, facing: motion.facing });
    return null;
  }

  it("hands back the same objects, not equal copies", () => {
    captureFrames();
    const model = world(["run-a", "run-b"]);
    const published: { phases: unknown; facing: unknown }[] = [];
    const tree = (agents: readonly HiveAgentState[]) => (
      <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
        <Probe agents={agents} layout={model.layout} onPublish={(p) => published.push(p)} />
      </HiveClockProvider>
    );
    const { rerender } = render(tree(model.agents));
    const before = published[published.length - 1]!;
    // Both must EXIST before identity means anything: `undefined === undefined`
    // would pass this against a hook that publishes no facing at all.
    expect(before.phases).toEqual(expect.any(Object));
    expect(before.facing).toEqual(expect.any(Object));
    // Weakness this closes: `expect.any(Object)` is satisfied by a single frozen
    // `{}` published for every floor forever, which then passes the identity
    // assertion below for the wrong reason. A facing is per body, so the keys are
    // the bodies — at first paint nothing has walked and each is at the initial
    // facing (`floorBodyFacing.test.tsx` pins that value).
    expect(Object.keys(before.facing as Record<string, string>).sort()).toEqual([
      "run-a",
      "run-b",
    ]);

    act(() => {
      rerender(tree(refetched(model).agents));
    });
    const after = published[published.length - 1]!;

    // Referential identity is the assertion the criterion names: a new-but-equal
    // object here re-renders every body on every poll, which is the cost this
    // discipline exists to avoid (useFloorMotion.ts:136-148).
    expect(after.phases).toBe(before.phases);
    expect(after.facing).toBe(before.facing);
  });

  it("still publishes a NEW object when something really changed", () => {
    // The other half, so the identity assertion above cannot be satisfied by an
    // implementation that simply never publishes anything again.
    captureFrames();
    const model = world(["run-a"]);
    const published: { phases: unknown; facing: unknown }[] = [];
    const tree = (agents: readonly HiveAgentState[]) => (
      <HiveClockProvider speedMultiplier={1} timelineKey="refetch">
        <Probe agents={agents} layout={model.layout} onPublish={(p) => published.push(p)} />
      </HiveClockProvider>
    );
    const { rerender } = render(tree(model.agents));
    const before = published[published.length - 1]!;
    expect(before.facing).toEqual(expect.any(Object));

    act(() => {
      rerender(tree(world(["run-a", "run-b"]).agents));
    });

    expect(published[published.length - 1]!.facing).not.toBe(before.facing);
  });
});

/**
 * `BUNDLE` is the vendored example, which omits `typing`: a `running` body falls
 * back to a single-frame `idle`, `BodyDraw.steps` is false, and `data-sprite-frame`
 * is the constant "0" whatever the floor does. Verified by mutation at 4a562c66d6 —
 * hard-wiring the paint's frame index to 0 leaves all five cases above green — so
 * the criterion's 'no sprite cell's drawn frame changed' half is re-asserted here on
 * a body whose frame CAN move. The other two halves (left/top and the published
 * identities) are already real above.
 */
function manualClock(startMs: number): Clock & { advance(ms: number): void } {
  let at = startMs;
  return { now: () => at, advance: (ms: number) => void (at += ms) };
}

function steppingBundle() {
  const bundle = exampleBundle("pam");
  const character = bundle.characters.pam!;
  character.animations.typing = { ...character.animations.walk!, name: "typing" };
  return bundle;
}

describe("criterion 4's drawn-frame half, on a body whose frame can move", () => {
  it("leaves a mid-cycle frame exactly where it was", async () => {
    const frames = captureFrames();
    const bundle = steppingBundle();
    const model = world(["run-a"]);
    const clock = manualClock(0);
    const tree = (m: HiveWorldModel) => (
      <HiveClockProvider clock={clock} speedMultiplier={1} timelineKey="refetch-stepping">
        <HiveCssFloor model={m} bundle={bundle} />
      </HiveClockProvider>
    );
    const { container, rerender } = render(tree(model));
    await waitFor(() => expect(snapshot(container)["run-a"]!.frame).toBe("0"), PROBE_WAIT);

    // Off frame 0 first: a refetch that re-anchored the cycle would snap back here.
    act(() => clock.advance(100));
    act(() => frames.pump(100));
    const before = snapshot(container)["run-a"]!;
    expect(before.frame).not.toBe("0");

    act(() => rerender(tree(refetched(model))));

    const after = snapshot(container)["run-a"]!;
    expect(after.frame).toBe(before.frame);
    expect(after.position).toBe(before.position);
    expect(after.left).toBe(before.left);
    expect(after.top).toBe(before.top);
  });
});
