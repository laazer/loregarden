import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import type { TicketDetail } from "../../../api/client";
import type { TicketWork } from "../../../hooks/useTicketWork";
import { DRIVE_TICKET_TO_DONE_PROMPT } from "../../../lib/dockChatPrompts";
import { TicketChatView } from "../TicketChatView";

jest.mock("../../../api/client");
// The page's own column is tested where it lives; here it only has to be there.
jest.mock("../TicketWorkflowColumn", () => ({
  TicketWorkflowColumn: () => <section aria-label="Workflow column" />,
}));
jest.mock("../../mergeQueue/TicketMergeQueueStrip", () => ({ TicketMergeQueueStrip: () => null }));

const mockApi = api as jest.Mocked<typeof api>;

const TICKET = {
  id: "t1",
  external_id: "lg-save-1",
  title: "Save button",
  state: "in_progress",
  workflow_stage_key: "implement",
  workflow_stage_name: "Implement",
  workflow_stage_status: "running",
  stages: [
    { key: "plan", name: "Plan" },
    { key: "implement", name: "Implement" },
  ],
  child_count: 0,
  delivery: { state: "not_landed" },
} as unknown as TicketDetail;

const WORK = {
  hasRunErrors: false,
  hasActiveRun: false,
  pendingApprovalCount: 0,
  ticketRuns: { data: [] },
  setLogRunId: jest.fn(),
} as unknown as TicketWork;

function renderView() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TicketChatView
          ticket={TICKET}
          work={WORK}
          expandedIds={new Set()}
          onOpenTicket={jest.fn()}
          onToggleChild={jest.fn()}
          onAddChild={jest.fn()}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  mockApi.triage.mockResolvedValue({ messages: [], run_status: "idle" } as never);
  mockApi.approvals.mockResolvedValue([]);
  mockApi.ticketAsides.mockResolvedValue([] as never);
  mockApi.ticket.mockResolvedValue(TICKET);
  mockApi.ticketCriteria.mockResolvedValue({ criteria: [] });
  mockApi.sendTriageMessage.mockResolvedValue({} as never);
  mockApi.ticketLedger.mockResolvedValue(LEDGER_EMPTY);
  mockApi.ticketArtifacts.mockResolvedValue({ items: [] } as never);
  // A running step tails its own log in the thread.
  mockApi.runLog.mockResolvedValue({ lines: [], status: "running", live: null } as never);
});

const LEDGER_EMPTY = { visits: [], total_runs: 0, reworked_stages: [], total_seconds: 0 };

function attempt(runId: string, status: string, started: string, finished: string | null) {
  return {
    run_id: runId,
    run_code: runId,
    agent_id: "a",
    skill_name: "",
    status,
    started_at: started,
    finished_at: finished,
    duration_seconds: null,
    error_tail: "",
  };
}

function visit(stageKey: string, status: string, started: string, finished: string | null) {
  return {
    stage_key: stageKey,
    visit_number: 1,
    status,
    is_parallel: false,
    attempts: [attempt(`run-${stageKey}`, status, started, finished)],
  };
}

it("opens an empty thread on Baxter's welcome, with the ask in it and no second composer", async () => {
  renderView();

  const hero = await screen.findByRole("region", { name: "Ask Baxter" });
  expect(screen.getByRole("heading", { level: 1, name: /^Good (morning|afternoon|evening)$/ })).toBeInTheDocument();
  expect(screen.getByText("Implement running")).toBeInTheDocument();
  expect(within(hero).getByRole("button", { name: DRIVE_TICKET_TO_DONE_PROMPT })).toBeInTheDocument();
  expect(screen.getAllByRole("textbox")).toHaveLength(1);
});

it("places each stage where it ended in the thread, and keeps the running one last", async () => {
  mockApi.triage.mockResolvedValue({
    messages: [
      { id: "m1", role: "user", content: "Why did plan stall?", created_at: "2026-12-01T10:00:00Z" },
      { id: "m2", role: "assistant", content: "It ran out of time.", created_at: "2026-12-01T12:00:00Z" },
    ],
    run_status: "idle",
  } as never);
  mockApi.ticketLedger.mockResolvedValue({
    ...LEDGER_EMPTY,
    visits: [
      visit("plan", "succeeded", "2026-12-01T10:30:00Z", "2026-12-01T11:00:00Z"),
      // Started before m2, still running: it belongs after every message.
      visit("implement", "running", "2026-12-01T11:30:00Z", null),
    ],
  } as never);
  renderView();

  const reply = await screen.findByText("It ran out of time.");
  const plan = await screen.findByText("Plan");
  const implement = screen.getByText("Implement", { selector: ".tl-stage" });
  const question = screen.getByText("Why did plan stall?");
  const follows = (a: Element, b: Element) =>
    Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  expect(follows(question, plan)).toBe(true);
  expect(follows(plan, reply)).toBe(true);
  expect(follows(reply, implement)).toBe(true);
  expect(screen.queryByRole("region", { name: "Ask Baxter" })).not.toBeInTheDocument();
});

it("floats the ticket's own cards beside its thread, Finish first", async () => {
  renderView();

  const cards = screen.getByRole("complementary", { name: "Ticket cards" });
  expect(cards).toContainElement(screen.getByRole("region", { name: "Finish" }));
  expect(cards).toContainElement(screen.getByRole("region", { name: "Workflow column" }));
  expect(await screen.findByText("Not landed yet")).toBeInTheDocument();
});

it("sends the drive go-ahead to this ticket's own thread", async () => {
  renderView();

  fireEvent.click(await screen.findByRole("button", { name: "Ask Baxter to finish this" }));

  await waitFor(() =>
    expect(mockApi.sendTriageMessage).toHaveBeenCalledWith("t1", DRIVE_TICKET_TO_DONE_PROMPT, expect.anything()),
  );
});

it("puts the cards away and brings them back", async () => {
  renderView();

  fireEvent.click(screen.getByRole("button", { name: "Hide the ticket cards" }));
  expect(screen.queryByRole("complementary", { name: "Ticket cards" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Show the ticket cards" }));
  expect(screen.getByRole("complementary", { name: "Ticket cards" })).toBeInTheDocument();
});

it("asks a posted question once: its card in the thread, not again in the trailing ask", async () => {
  const approval = (id: string, title: string, kind: string) => ({
    id,
    title,
    kind,
    level: "medium",
    status: "pending",
    stage_key: "implement",
    stage_name: "Implement",
    impact: "",
    checklist: [],
    route_options: [],
    ticket_id: "t1",
    ticket_external_id: "lg-save-1",
    workspace_slug: "loregarden",
    run_id: "",
    tool_name: "",
    tool_input_json: "{}",
    cli_adapter: "",
  });
  mockApi.approvals.mockResolvedValue([
    approval("ap-question", "Assumed — Save button", "operator_question"),
    approval("ap-gate", "Gate — Implement", "workflow_gate"),
  ] as never);
  mockApi.ticketOperatorQuestions.mockResolvedValue({ ticket: "lg-save-1", questions: [] } as never);
  mockApi.triage.mockResolvedValue({
    messages: [
      {
        id: "m1",
        role: "system",
        content: "`lg-save-1` asked a question.",
        created_at: "2026-12-01T10:00:00Z",
        parts: [
          { primitive: "text", content: "`lg-save-1` asked a question." },
          { primitive: "operator_question", approval_id: "ap-question", ticket_id: "t1" },
        ],
      },
    ],
    run_status: "idle",
  } as never);
  renderView();

  const asking = await screen.findByRole("region", { name: "Agent is asking" });
  expect(within(asking).getByText("Gate — Implement")).toBeInTheDocument();
  expect(within(asking).queryByText("Assumed — Save button")).not.toBeInTheDocument();
  expect(within(asking).getByRole("button", { name: "Open in Review" })).toBeInTheDocument();
});

it("sends a message typed while the thread waits on background work", async () => {
  mockApi.triage.mockResolvedValue({
    messages: [{ id: "m1", role: "user", content: "push it", created_at: "2026-12-01T00:00:00Z" }],
    run_status: "waiting",
    wait: null,
  } as never);
  renderView();
  await screen.findByRole("button", { name: "Stop" });

  const box = screen.getByRole("textbox");
  fireEvent.change(box, { target: { value: "is this stuck?" } });
  fireEvent.keyDown(box, { key: "Enter" });

  await waitFor(() =>
    expect(mockApi.sendTriageMessage).toHaveBeenCalledWith(
      "t1",
      "is this stuck?",
      expect.objectContaining({ queue_if_busy: true }),
    ),
  );
});
