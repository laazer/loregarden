/**
 * The world model over live runs: stations, flights, events and the floor's
 * own labels.
 *
 * `lg-hive-workplace-900` changed this module's input from one ticket's
 * `WorkflowStageView[]` to `HiveRunBody[]` (R5), so the tests that pinned the
 * removed behaviour — the fold to one entry per `agent_id`, crew expansion, and
 * the positional desk cursor that stopped placing bodies when the row ran out —
 * are gone with it. Desk stability is `deskAllocation.test.ts` and
 * `worldModelFromRuns.test.ts`; what is left here is everything else the model
 * draws.
 */

import { runBodies, runBody } from "../../../test/hiveRunBodies";
import { agentStatusSnapshot, buildHiveWorld } from "../worldModel";

describe("buildHiveWorld", () => {
  it("maps runs onto stations and agents", () => {
    const model = buildHiveWorld(
      [
        runBody({ id: "run-plan", agentId: "planner", status: "finished", stageKey: "plan" }),
        runBody({ id: "run-impl", agentId: "backend_implementer", status: "running" }),
      ],
      { skin: "officeplace" },
    );

    expect(model.idle).toBe(false);
    expect(model.floorTitle).toBe("Officeplace floor");
    expect(model.orchestratorLabel).toBe("Regional Manager");
    expect(model.orchestratorActive).toBe(true);
    expect(model.agents).toHaveLength(2);
    expect(model.stations).toHaveLength(5);

    const coder = model.agents.find((agent) => agent.agentId === "backend_implementer")!;
    expect(coder.station).toBe("coding");
    expect(coder.motion).toBe("working");
    expect(coder.showTool).toBe(true);

    const codingStation = model.stations.find((station) => station.id === "coding")!;
    expect(codingStation.active).toBe(true);
    expect(codingStation.label).toBe("Cubicle");
    expect(codingStation.occupiedBy).toContain("run-impl");
  });

  it("returns idle for an empty feed", () => {
    const model = buildHiveWorld([], { skin: "runeplace" });

    expect(model.idle).toBe(true);
    expect(model.agents).toHaveLength(0);
  });

  it("emits waiting and error events", () => {
    const model = buildHiveWorld([runBody({ id: "run-blocked", status: "blocked" })], {
      skin: "netplace",
      hasErrorArtifact: true,
    });

    expect(model.waitingProp.visible).toBe(true);
    expect(model.waitingProp.label).toBe("Coffee Machine");
    expect(model.events.some((event) => event.kind === "waiting")).toBe(true);
    expect(model.events.some((event) => event.kind === "error" && event.label === "HR Meeting"))
      .toBe(true);
  });

  it("emits context/diff flights on status transitions", () => {
    const first = buildHiveWorld([runBody({ id: "run-impl", status: "running" })], {
      skin: "starplace",
      previousStatuses: { "run-impl": "pending" },
    });
    expect(first.flights).toHaveLength(1);
    expect(first.flights[0]?.kind).toBe("context");
    expect(first.flights[0]?.label).toBe("Binder");

    const second = buildHiveWorld([runBody({ id: "run-impl", status: "finished" })], {
      skin: "starplace",
      previousStatuses: agentStatusSnapshot(first.agents),
    });
    expect(second.flights.some((f) => f.kind === "diff" && f.label === "Stack of Papers"))
      .toBe(true);
  });

  it("emits one flight per run, keyed on the run id", () => {
    // The snapshot keys on the body id, which is now the run id — two runs of
    // the same agent are two bodies and two independent transitions.
    const model = buildHiveWorld(
      [
        runBody({ id: "run-a", agentId: "static_qa", status: "running" }),
        runBody({ id: "run-b", agentId: "static_qa", status: "running" }),
      ],
      { skin: "officeplace", previousStatuses: { "run-a": "pending" } },
    );

    expect(model.flights).toHaveLength(1);
  });

  it("gives every seated body its own desk", () => {
    const model = buildHiveWorld(runBodies(6), { skin: "officeplace" });
    const desks = model.agents
      .filter((agent) => agent.hasDesk)
      .map((agent) => `${agent.desk.x},${agent.desk.y}`);

    expect(new Set(desks).size).toBe(desks.length);
  });
});
