import { foldsAway, gateIndexRows, sortGateRows } from "../gateIndex";
import { stage, workflow, workspace } from "./gateStudioFixtures";

const usage = [
  { template_slug: "busy", tickets: 40, open: 3, last_used_at: "2026-12-01T00:00:00" },
  { template_slug: "quiet", tickets: 2, open: 0, last_used_at: "2026-11-01T00:00:00" },
];
const flows = [
  workflow({ slug: "busy", name: "Busy", published_template_slug: "busy", published_template_id: "t1" }),
  workflow({
    slug: "quiet",
    name: "Quiet",
    published_template_slug: "quiet",
    published_template_id: "t2",
    stages: [
      stage({ key: "a", gate_commands: ["pytest", "mypy"] }),
      stage({ key: "b", stage_type: "gate", gate_commands: ["pytest"] }),
      stage({
        key: "c",
        exit_actions_enabled: true,
        exit_actions: [{ key: "x", label: "X", requirement: { kind: "operator_judgment", decision_prompt: "" } }],
      }),
    ],
  }),
  workflow({ slug: "blobert-tdd", name: "Blobert TDD", published_template_id: "t3" }),
  workflow({ slug: "unused", name: "Unused", published_template_slug: "unused", published_template_id: "t4" }),
];

describe("gate index", () => {
  const rows = gateIndexRows(flows, usage, workspace());

  it("counts distinct stage gates, gate stages and exit actions per workflow", () => {
    const quiet = rows.find((row) => row.workflow.slug === "quiet");
    expect(quiet).toMatchObject({ stageGates: 2, gateStages: 1, exitActions: 1, tickets: 2, runsHere: false });
  });

  it("counts a workflow's every-handoff gates with its stage gates, each command once", () => {
    const [row] = gateIndexRows(
      [workflow({ gate_commands: ["ruff", "pytest"], stages: [stage({ gate_commands: ["pytest", "mypy"] })] })],
      [],
      workspace(),
    );
    expect(row.stageGates).toBe(3);
  });

  it("keeps the workspace's own workflow first whatever the sort", () => {
    const byName = sortGateRows(rows, "name", "ascending").map((row) => row.workflow.slug);
    expect(byName).toEqual(["blobert-tdd", "busy", "quiet", "unused"]);
    const byTickets = sortGateRows(rows, "tickets", "descending").map((row) => row.workflow.slug);
    expect(byTickets).toEqual(["blobert-tdd", "busy", "quiet", "unused"]);
    const byGates = sortGateRows(rows, "stageGates", "descending").map((row) => row.workflow.slug);
    expect(byGates[0]).toBe("blobert-tdd");
    expect(byGates[1]).toBe("quiet");
  });

  it("folds away workflows no ticket used, never the one that runs here", () => {
    expect(rows.filter(foldsAway).map((row) => row.workflow.slug)).toEqual(["unused"]);
  });
});
