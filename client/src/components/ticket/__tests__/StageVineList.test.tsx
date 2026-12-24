import { render, screen, within } from "@testing-library/react";

import type { WorkflowStageView } from "../../../api/types";
import { StageVineList } from "../StageVineList";

function stage(overrides: Partial<WorkflowStageView>): WorkflowStageView {
  return {
    key: "playtest",
    name: "Playtest",
    status: "wont_do",
    order: 3,
    agent_id: "",
    skill_name: "",
    optional: true,
    note: "",
    stage_type: "agent",
    agents: [],
    model: "",
    ...overrides,
  };
}

function nodes(container: HTMLElement) {
  return [...container.querySelectorAll<HTMLElement>(".vine-node")].map((node) => ({
    mark: node.dataset.mark,
    side: node.classList.contains("vine-node--left") ? "left" : "right",
    stem: node.querySelector(".vine-stem path")?.getAttribute("d") ?? null,
    grown: node.querySelector(".vine-stem")?.classList.contains("is-grown") ?? false,
  }));
}

describe("StageVineList", () => {
  const run = [
    stage({ key: "triage", name: "Triage", status: "done", optional: false }),
    stage({ key: "plan", name: "Plan", status: "wont_do" }),
    stage({ key: "spec", name: "Spec", status: "running", optional: false }),
    stage({ key: "tests", name: "Tests", status: "pending", optional: false }),
  ];

  it("draws a leaf, a stub, the open bud and a closed bud, with the stem grown past the run", () => {
    const { container } = render(<StageVineList stages={run} currentStageKey="spec" />);

    expect(nodes(container).map((n) => [n.mark, n.grown])).toEqual([
      ["leaf", true],
      ["pruned", true],
      ["bud-open", false],
      ["bud-closed", false],
    ]);
    expect(nodes(container).at(-1)?.stem).toBeNull();
    // Decoration: the row says it in words.
    expect(container.querySelector(".vine-node")).toHaveAttribute("aria-hidden", "true");
    const current = screen.getByRole("listitem", { current: "step" });
    expect(current).toHaveTextContent("Running, current stage");
  });

  it("grows downward when a stage is appended, and no row above moves, flips or changes", () => {
    const { container, rerender } = render(<StageVineList stages={run} currentStageKey="spec" />);
    const before = nodes(container);

    rerender(
      <StageVineList
        stages={[...run, stage({ key: "tests-2", name: "Tests (again)", status: "pending", optional: false })]}
        currentStageKey="spec"
      />,
    );
    const after = nodes(container);

    expect(after).toHaveLength(5);
    expect(after.slice(0, 3)).toEqual(before.slice(0, 3));
    expect(after[3]).toEqual({ ...before[3], stem: expect.any(String) });
  });

  it("keeps a window's nodes shaped as they are in the full list", () => {
    const full = render(<StageVineList stages={run} currentStageKey="spec" />);
    const whole = nodes(full.container);
    full.unmount();

    const { container } = render(<StageVineList stages={run.slice(1, 3)} startIndex={1} currentStageKey="spec" />);
    expect(nodes(container).map((n) => n.side)).toEqual(whole.slice(1, 3).map((n) => n.side));
  });

  it("marks done stages after the running one as rerunning, on the vine and in words", () => {
    const { container } = render(
      <StageVineList
        stages={[
          stage({ key: "plan", name: "Plan", status: "done", optional: false }),
          stage({ key: "spec", name: "Spec", status: "running", optional: false }),
          stage({ key: "tests", name: "Tests", status: "done", optional: false }),
        ]}
        currentStageKey="spec"
      />,
    );

    const rerun = [...container.querySelectorAll<HTMLElement>(".vine-node")].map((node) => node.dataset.rerun ?? null);
    expect(rerun).toEqual([null, null, "true"]);
    expect(screen.getAllByText(/runs again/)).toHaveLength(1);
  });

  it("puts each stage's own controls at the end of its panel row", () => {
    render(<StageVineList stages={run} currentStageKey="spec" renderActions={(s) => <button>{`Menu ${s.name}`}</button>} />);

    const rows = screen.getAllByRole("listitem");
    expect(within(rows[2]).getByRole("button", { name: "Menu Spec" })).toBeInTheDocument();
  });

  describe("as a card", () => {
    it("says each stage's status, agent and why it was pruned, which a panel row leaves to the page", () => {
      const stages = [
        stage({ key: "plan", name: "Plan", status: "done", optional: false, agent_id: "planner", skill_name: "plan" }),
        stage({ note: "No player-facing change to play test" }),
      ];
      const card = render(<StageVineList density="card" stages={stages} currentStageKey="plan" />);

      expect(screen.getByText("Done")).toBeInTheDocument();
      expect(screen.getByText("planner · plan")).toBeInTheDocument();
      expect(screen.getByText("No player-facing change to play test")).toBeInTheDocument();
      card.unmount();

      const { container } = render(<StageVineList stages={stages} currentStageKey="plan" />);
      expect(container.querySelector(".twf-detail")).toBeNull();
      expect(screen.queryByText("planner · plan")).toBeNull();
    });

    it("renders no detail line when a stage has no agent and no note", () => {
      const { container } = render(<StageVineList density="card" stages={[stage({})]} currentStageKey="implement" />);
      expect(container.querySelector(".twf-detail")).toBeNull();
    });
  });
});
