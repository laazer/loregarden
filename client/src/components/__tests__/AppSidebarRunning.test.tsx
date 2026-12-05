/**
 * The sidebar's Running section: one row per ticket holding a slot, linking to
 * that ticket, and distinct words for an idle queue and an unreachable one.
 */

import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import type { ActiveRun } from "../../lib/queueSocket";
import { useQueueStatus, type QueueStatusValue } from "../../state/QueueStatusContext";
import { SidebarRunningSection } from "../AppSidebarRunning";

jest.mock("../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

const mockQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;

const TICKET_A = "11111111-1111-4111-8111-111111111111";
const TICKET_B = "22222222-2222-4222-8222-222222222222";

function run(overrides: Partial<ActiveRun>): ActiveRun {
  return {
    run_id: "run",
    ticket_id: TICKET_A,
    slot_number: 1,
    elapsed_seconds: 30,
    status: "running",
    agent_id: "agent",
    ticket_title: "Ticket A",
    ticket_code: "LG-1",
    ticket_state: "in_progress",
    ...overrides,
  } as ActiveRun;
}

function queue(value: Partial<QueueStatusValue>) {
  mockQueueStatus.mockReturnValue({
    activeRuns: [],
    error: null,
    loading: false,
    ...value,
  } as QueueStatusValue);
}

function renderSection(path = "/") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <SidebarRunningSection headingId="running-heading" />
    </MemoryRouter>,
  );
  return screen.getByRole("list", { name: "Running" });
}

test("one row per ticket, linking to it, in slot order", () => {
  queue({
    activeRuns: [
      run({ run_id: "b", ticket_id: TICKET_B, ticket_title: "Ticket B", slot_number: 2 }),
      run({ run_id: "a1", slot_number: 1, elapsed_seconds: 30 }),
      // Same ticket behind a second run row: still one entry.
      run({ run_id: "a2", slot_number: 1, elapsed_seconds: 90 }),
    ],
  });
  const list = renderSection();

  const links = within(list).getAllByRole("link");
  expect(links).toHaveLength(2);
  expect(links[0]).toHaveTextContent("Ticket A");
  expect(links[0]).toHaveAttribute("href", `/tickets/${TICKET_A}/timeline`);
  expect(links[1]).toHaveAttribute("href", `/tickets/${TICKET_B}/timeline`);
});

test("the ticket on screen is marked current", () => {
  queue({ activeRuns: [run({})] });
  const list = renderSection(`/tickets/${TICKET_A}/logs`);

  expect(within(list).getByRole("link")).toHaveAttribute("aria-current", "page");
});

test("an idle queue and an unreachable one say different things", () => {
  queue({ activeRuns: [] });
  const idle = renderSection();
  const idleText = idle.textContent;
  expect(within(idle).queryByRole("link")).toBeNull();
  expect(idleText).not.toBe("");

  document.body.innerHTML = "";
  queue({ activeRuns: [], error: "boom" });
  const failed = renderSection();
  expect(within(failed).getByRole("status")).toBeInTheDocument();
  expect(failed.textContent).not.toBe(idleText);
});

test("a running ticket's ring closes as far as its settled stages, and says so in words", () => {
  queue({ activeRuns: [run({ stages_done: 4, stages_total: 9 })] });
  const list = renderSection();

  const link = within(list).getByRole("link");
  expect(link).toHaveTextContent("Ticket A, 4 of 9 stages done");
  const progress = link.querySelector(".app-sidebar-ring-progress");
  const [filled, ofTotal] = progress!.getAttribute("stroke-dasharray")!.split(" ").map(Number);
  expect(filled / ofTotal).toBeCloseTo(4 / 9, 2);
  // Nothing turns: a live run lights the centre instead of a spinning arc.
  expect(link.querySelectorAll(".app-sidebar-ring circle")).toHaveLength(3);
  expect(link.querySelector(".app-sidebar-ring-live")).not.toBeNull();
});

test("stages a rework will run again draw as their own arc, not as progress", () => {
  // 9 of 12 done, but 3 of those sit past the active stage.
  queue({ activeRuns: [run({ stages_done: 9, stages_rerun: 3, stages_total: 12 })] });
  const link = within(renderSection()).getByRole("link");

  expect(link).toHaveTextContent("9 of 12 stages done, 3 to rerun");
  const dash = (selector: string) => {
    const [filled, ofTotal] = link.querySelector(selector)!.getAttribute("stroke-dasharray")!.split(" ").map(Number);
    return filled / ofTotal;
  };
  expect(dash(".app-sidebar-ring-progress")).toBeCloseTo(6 / 12, 2);
  expect(dash(".app-sidebar-ring-rerun")).toBeCloseTo(3 / 12, 2);
  // It starts past the six settled stages and the one running: 7/12 of a turn from twelve o'clock.
  expect(link.querySelector(".app-sidebar-ring-rerun")!.getAttribute("transform")).toBe(
    `rotate(${-90 + (7 / 12) * 360} 9 9)`,
  );
});

test("a ticket with no workflow yet shows a dashed track, not an invented fraction", () => {
  queue({ activeRuns: [run({ stages_done: null, stages_total: null, status: "queued" })] });
  const list = renderSection();

  const link = within(list).getByRole("link");
  expect(link).not.toHaveTextContent("stages done");
  expect(link.querySelector(".app-sidebar-ring-progress")).toBeNull();
  expect(link.querySelector(".app-sidebar-ring-track")).toHaveClass("is-unknown");
});

test("a run quiet for ten minutes says so in place of its elapsed time", () => {
  queue({
    activeRuns: [
      run({
        run_id: "busy",
        elapsed_seconds: 547,
        activity_text: "Walk passed. Generating the remaining sheets next",
        activity_quiet_seconds: 288,
      }),
      run({
        run_id: "hung",
        ticket_id: TICKET_B,
        ticket_title: "Ticket B",
        slot_number: 2,
        elapsed_seconds: 1500,
        activity_text: "call · Bash · pytest",
        activity_quiet_seconds: 720,
      }),
    ],
  });
  const [busy, hung] = within(renderSection()).getAllByRole("link");

  expect(busy).toHaveTextContent("9m 7s");
  expect(busy).not.toHaveTextContent("quiet");
  expect(busy).toHaveAccessibleName(/latest: Walk passed/);
  expect(hung).toHaveTextContent("quiet 12m 0s");
  expect(hung).not.toHaveTextContent("25m 0s");
  expect(hung).toHaveAttribute("title", "call · Bash · pytest");
});
