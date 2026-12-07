/**
 * Home's Running now cards say what each run last did and how long it has been
 * quiet, so a hung run stands out from a busy one.
 */

import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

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

test("a run that has written nothing yet shows only its elapsed time", () => {
  const [card] = renderCards([run({ activity_text: "", activity_quiet_seconds: null })]);

  expect(card).toHaveTextContent("9m 7s");
  expect(card).not.toHaveTextContent("quiet");
});
