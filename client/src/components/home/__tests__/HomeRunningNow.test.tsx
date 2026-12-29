/**
 * Home's Running now cards say what each run last did and how long it has been
 * quiet, so a hung run stands out from a busy one.
 */

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import type { TicketSummary, WorkflowStageView } from "../../../api/types";
import type { ActiveRun } from "../../../lib/queueSocket";
import { HomeRunningNow } from "../HomeRunningNow";

function run(overrides: Partial<ActiveRun>): ActiveRun {
  return {
    run_id: "run",
    ticket_id: "t1",
    slot_number: 1,
    elapsed_seconds: 547,
    status: "running",
    agent_id: "sprite-artist",
    ticket_title: "Sprite batch: Dwayne Schryke pilot",
    ticket_code: "blob-sprite-studio-190",
    ...overrides,
  } as ActiveRun;
}

function renderCards(runs: ActiveRun[]) {
  render(
    <MemoryRouter>
      <HomeRunningNow
        runs={runs}
        ticketsById={new Map()}
        lanes={{ busy: runs.length, max: 6 }}
        error={null}
        onOpenTicket={jest.fn()}
      />
    </MemoryRouter>,
  );
  return within(screen.getByRole("list")).getAllByRole("button");
}

test("a card shows the run's latest line, and how long it has been quiet once it is", () => {
  const [writing, waiting, hung] = renderCards([
    run({ activity_text: "call · Bash · grep", activity_quiet_seconds: 4 }),
    run({
      ticket_id: "t2",
      activity_text: "Walk passed. Generating the remaining sheets next",
      activity_quiet_seconds: 288,
    }),
    run({ ticket_id: "t3", activity_text: "call · Bash · pytest", activity_quiet_seconds: 720 }),
  ]);

  expect(writing).toHaveTextContent("call · Bash · grep");
  expect(writing).not.toHaveTextContent("quiet");
  expect(waiting).toHaveTextContent("Walk passed. Generating the remaining sheets next");
  expect(within(waiting).getByText(/quiet 4m 48s/)).not.toHaveAttribute("data-flagged");
  expect(within(hung).getByText(/quiet 12m 0s/)).toHaveAttribute("data-flagged", "true");
});

test("a run that has written nothing yet says so beside its elapsed time", () => {
  const [card] = renderCards([run({ activity_text: "", activity_quiet_seconds: null })]);

  expect(card).toHaveTextContent("9m 7s");
  expect(card).toHaveTextContent("Has not written anything yet");
  expect(card).not.toHaveTextContent("quiet");
});

function stage(key: string, status: WorkflowStageView["status"]): WorkflowStageView {
  return { key, name: key, status, agent_id: "", skill_name: "", optional: false, note: "", stage_type: "agent", agents: [] };
}

test("a vine has a leaf per finished stage, fades only past the quiet limit, and opens its ticket", () => {
  const stages = [stage("plan", "done"), stage("build", "done"), stage("review", "running"), stage("land", "pending")];
  const ticketsById = new Map(["t1", "t2"].map((id) => [id, { id, stages } as unknown as TicketSummary]));
  const onOpenTicket = jest.fn();
  render(
    <MemoryRouter>
      <HomeRunningNow
        runs={[run({ activity_quiet_seconds: 90 }), run({ ticket_id: "t2", activity_quiet_seconds: 900 })]}
        ticketsById={ticketsById}
        lanes={{ busy: 2, max: 6 }}
        error={null}
        onOpenTicket={onOpenTicket}
      />
    </MemoryRouter>,
  );

  const [busy, hung] = screen.getAllByRole("button");
  expect(busy.querySelectorAll('[data-mark="leaf"]')).toHaveLength(2);
  expect(busy.querySelectorAll('[data-mark="bud-open"]')).toHaveLength(1);
  expect(busy).toHaveTextContent("2 of 4 stages done");
  expect(busy.querySelectorAll('[data-mark="bud-closed"]')).toHaveLength(1);
  expect(within(busy).getByText("review")).toBeVisible();
  expect(busy.querySelector("[data-quiet]")).toBeNull();
  expect(hung.querySelector("[data-quiet]")).not.toBeNull();

  fireEvent.click(hung);
  expect(onOpenTicket).toHaveBeenCalledWith("t2");
});

test("a run from another workspace shows its count without a vine", () => {
  const [card] = renderCards([run({ stages_done: 3, stages_total: 9 })]);

  expect(card).toHaveTextContent("3 of 9 stages done");
  expect(card.querySelector(".vine-row")).toBeNull();
});
