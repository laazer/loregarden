import {
  agentWorkflowCounts,
  changedStageKeys,
  gateRows,
  removeStageGate,
  renameStageGate,
  setStageGate,
  stageAgentSlugs,
  stageSummaries,
} from "../gateAssignment";
import { agent, stage, workflow } from "./gateStudioFixtures";

const implement = stage({ key: "implement", order: 1, gate_commands: ["pytest -x"] });
const verify = stage({ key: "verify", name: "Verify", order: 2, agent_id: "verifier", gate_commands: [] });

describe("gateRows", () => {
  it("lists workspace commands first, on every stage, then stage commands on their own stages", () => {
    expect(gateRows(["ruff check"], [implement, verify])).toEqual([
      { command: "ruff check", scope: "workspace", stageKeys: ["implement", "verify"], duplicatedOn: [] },
      { command: "pytest -x", scope: "stages", stageKeys: ["implement"], duplicatedOn: [] },
    ]);
  });

  it("gives a command assigned to several stages one row naming all of them", () => {
    const both = [implement, { ...verify, gate_commands: ["pytest -x"] }];
    expect(gateRows([], both)).toEqual([
      { command: "pytest -x", scope: "stages", stageKeys: ["implement", "verify"], duplicatedOn: [] },
    ]);
  });

  it("folds a stage copy of a workspace command into the workspace row and says it runs twice there", () => {
    const rows = gateRows(["pytest -x"], [implement, verify]);
    expect(rows).toEqual([
      { command: "pytest -x", scope: "workspace", stageKeys: ["implement", "verify"], duplicatedOn: ["implement"] },
    ]);
  });

  it("has no rows when nothing is assigned anywhere", () => {
    expect(gateRows([], [verify])).toEqual([]);
  });
});

describe("stage gate edits", () => {
  it("adds a command to the end of one stage and leaves the others untouched", () => {
    const next = setStageGate([implement, verify], "mypy", "implement", true);
    expect(next[0].gate_commands).toEqual(["pytest -x", "mypy"]);
    expect(next[1]).toBe(verify);
  });

  it("does not add a command twice", () => {
    const next = setStageGate([implement], "pytest -x", "implement", true);
    expect(next[0]).toBe(implement);
  });

  it("removes a command from one stage", () => {
    expect(setStageGate([implement], "pytest -x", "implement", false)[0].gate_commands).toEqual([]);
  });

  it("renames a command on every stage, in place, without leaving a duplicate", () => {
    const stages = [
      { ...implement, gate_commands: ["a", "pytest -x", "b"] },
      { ...verify, gate_commands: ["pytest -x", "pytest -q"] },
    ];
    const next = renameStageGate(stages, "pytest -x", "pytest -q");
    expect(next.map((s) => s.gate_commands)).toEqual([["a", "pytest -q", "b"], ["pytest -q"]]);
  });

  it("removes a command from every stage", () => {
    const stages = [implement, { ...verify, gate_commands: ["pytest -x", "mypy"] }];
    expect(removeStageGate(stages, "pytest -x").map((s) => s.gate_commands)).toEqual([[], ["mypy"]]);
  });

  it("names exactly the stages an edit changed", () => {
    const next = setStageGate([implement, verify], "mypy", "verify", true);
    expect(changedStageKeys([implement, verify], next)).toEqual(["verify"]);
  });
});

describe("stage agents", () => {
  const routed = stage({
    agent_id: "planner",
    classify_routes: [
      { languages: [], specialties: [], agent_id: "backend", skill_name: "", default: true },
      { languages: [], specialties: [], agent_id: "planner", skill_name: "", default: false },
    ],
    parallel_agents: [{ agent_id: "reviewer", skill_name: "" }],
  });

  it("names each agent a stage runs once, its own first", () => {
    expect(stageAgentSlugs(routed)).toEqual(["planner", "backend", "reviewer"]);
  });

  it("counts the workflows that run each agent, once per workflow", () => {
    const counts = agentWorkflowCounts([
      workflow({ stages: [routed, stage({ agent_id: "planner" })] }),
      workflow({ slug: "other", stages: [stage({ agent_id: "planner" })] }),
    ]);
    expect(counts.get("planner")).toBe(2);
    expect(counts.get("reviewer")).toBe(1);
  });

  it("summarises stages in workflow order, saying which agents it could not find", () => {
    const summaries = stageSummaries([verify, implement], ["ruff", "ruff", "mypy"], [agent()]);
    expect(summaries.map((s) => s.stage.key)).toEqual(["implement", "verify"]);
    expect(summaries[0]).toMatchObject({ workspaceCount: 2, missingAgents: [] });
    expect(summaries[0].agents.map((a) => a.slug)).toEqual(["backend_implementer"]);
    expect(summaries[1].missingAgents).toEqual(["verifier"]);
  });
});
