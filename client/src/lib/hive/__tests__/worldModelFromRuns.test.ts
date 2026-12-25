/**
 * The world model is built from live runs, and from nothing else.
 *
 * `lg-hive-workplace-900`, requirements **R5** and **R8-a**. `buildHiveWorld`
 * took `WorkflowStageView[]` — one ticket's stages — and folded them to one
 * entry per `agent_id`. It now takes `HiveRunBody[]`, keyed on the run id, with
 * every caller migrated in the same change: no overload, no adapter kept for a
 * per-ticket case, no second entry point.
 *
 * Written before the signature changes.
 */

import { getHiveLayout } from "../layouts";
import { MAX_LANE_COUNT } from "../laneCount";
import type { HiveRunBody } from "../runBodies";
import { buildHiveWorld } from "../worldModel";

function body(overrides: Partial<HiveRunBody> = {}): HiveRunBody {
  return {
    id: "run-1",
    ticketId: "ticket-1",
    ticketTitle: "A ticket",
    workspaceName: "loregarden",
    workspaceSlug: "loregarden",
    agentId: "backend_implementer",
    stageKey: "implement",
    status: "running",
    elapsedSeconds: 42,
    lastSeenAt: "2026-11-27T11:59:30Z",
    liveness: "live",
    ...overrides,
  };
}

const SKIN = { skin: "officeplace" as const };

describe("buildHiveWorld over run bodies (R5)", () => {
  it("returns one agent per body, with the run ids as agent ids, in order (R5-a)", () => {
    const bodies = [body({ id: "run-c" }), body({ id: "run-a" }), body({ id: "run-b" })];

    const world = buildHiveWorld(bodies, SKIN);

    expect(world.agents.map((agent) => agent.id)).toEqual(["run-c", "run-a", "run-b"]);
  });

  it("does not expand a crew: one run is one agent and one body", () => {
    // `crewForStation` multiplied bodies per station, which breaks "one
    // character per live run" on any skin that staffs a station with a cast.
    const bodies = Array.from({ length: 5 }, (_, n) =>
      body({ id: `run-${n}`, agentId: "backend_implementer" }),
    );

    expect(buildHiveWorld(bodies, SKIN).agents).toHaveLength(5);
  });

  it("keeps a body whose agent is unknown, with a defined station and cast", () => {
    // `agentId: null` is a real reading (R4-c); a body dropped here is a run
    // the operator cannot see at all.
    const world = buildHiveWorld([body({ id: "run-x", agentId: null })], SKIN);

    expect(world.agents).toHaveLength(1);
    expect(world.agents[0]!.station).toBeDefined();
    expect(world.agents[0]!.cast).toBeDefined();
  });

  it("keeps a finished or cancelled body on the floor until the feed drops it", () => {
    const world = buildHiveWorld(
      [body({ id: "run-done", status: "finished" }), body({ id: "run-gone", status: "wont_do" })],
      SKIN,
    );

    expect(world.agents.map((agent) => agent.id)).toEqual(["run-done", "run-gone"]);
  });

  it("builds an empty world from an empty feed without throwing", () => {
    const world = buildHiveWorld([], SKIN);

    expect(world.agents).toEqual([]);
    expect(world.idle).toBe(true);
  });

  it("holds its desks through a rebuild over the same ids (R6-a through the model)", () => {
    const bodies = [body({ id: "A" }), body({ id: "B" }), body({ id: "C" })];
    const first = buildHiveWorld(bodies, SKIN);
    const second = buildHiveWorld(bodies, { ...SKIN, previousDesks: first.deskIndices });

    expect(second.agents.map((a) => a.desk)).toEqual(first.agents.map((a) => a.desk));
  });

  it("does not move a body because its status changed (R6-d)", () => {
    const first = buildHiveWorld([body({ id: "A" }), body({ id: "B" })], SKIN);
    const blocked = buildHiveWorld(
      [body({ id: "A", status: "blocked" }), body({ id: "B", status: "awaiting" })],
      { ...SKIN, previousDesks: first.deskIndices },
    );

    expect(blocked.deskIndices).toEqual(first.deskIndices);
    expect(blocked.agents.map((a) => a.desk)).toEqual(first.agents.map((a) => a.desk));
  });

  it("marks a blocked body in place rather than walking it to the waiting prop", () => {
    // `targetForAgent` sent awaiting/blocked bodies to `waitingPosition`;
    // criterion 3 says they are marked in place, not moved.
    const world = buildHiveWorld([body({ id: "A", status: "blocked" })], SKIN);
    const agent = world.agents[0]!;

    expect(agent.target).toEqual(agent.desk);
  });
});

describe("more bodies than desks is visible, never silent (R8-a)", () => {
  /**
   * The officeplace layout, because that is the one every build uses:
   * `resolveHiveSkinId` coerces any skin outside `HIVE_ENABLED_SKIN_IDS` to
   * officeplace, which is what the netplace and starplace label assertions in
   * `worldModel.test.ts` depend on. This block originally named `runeplace` and
   * its own layout's numbers, and would have passed only if that coercion did
   * not happen.
   *
   * The row is derived from the drawn seats (R7-a), so the counts are derived
   * from the row rather than written down: the invariant is "every body comes
   * back, the row's worth are seated, the rest are counted", not "13".
   */
  const SEATS = getHiveLayout("officeplace").deskRow.length;
  const SURPLUS = 3;
  const bodies = () =>
    Array.from({ length: SEATS + SURPLUS }, (_, n) => body({ id: `run-${n}` }));

  it("has a row that seats at least the lane ceiling to test against", () => {
    expect(SEATS).toBeGreaterThanOrEqual(MAX_LANE_COUNT);
  });

  it("returns every body, seats the row and strands the rest", () => {
    const world = buildHiveWorld(bodies(), SKIN);

    expect(world.agents).toHaveLength(SEATS + SURPLUS);
    expect(world.agents.filter((agent) => agent.hasDesk)).toHaveLength(SEATS);
    expect(world.agents.filter((agent) => !agent.hasDesk)).toHaveLength(SURPLUS);
    expect(world.withoutDesk).toBe(SURPLUS);
  });

  it("stands the surplus at the layout's waiting position", () => {
    const waiting = getHiveLayout("officeplace").waitingPosition;

    const world = buildHiveWorld(bodies(), SKIN);

    for (const agent of world.agents.filter((a) => !a.hasDesk)) {
      expect(agent.desk).toEqual(waiting);
    }
  });

  it("strands the last three in feed order, not an arbitrary three", () => {
    const world = buildHiveWorld(bodies(), SKIN);

    expect(world.agents.filter((a) => !a.hasDesk).map((a) => a.id)).toEqual([
      `run-${SEATS}`,
      `run-${SEATS + 1}`,
      `run-${SEATS + 2}`,
    ]);
  });

  it("reports no surplus when every body is seated", () => {
    // Mutation guard: a hardcoded count, or `bodies.length - deskRow.length`
    // without a floor at zero, gives a negative "+-9 without a desk".
    const world = buildHiveWorld([body({ id: "A" }), body({ id: "B" })], SKIN);

    expect(world.withoutDesk).toBe(0);
  });
});
