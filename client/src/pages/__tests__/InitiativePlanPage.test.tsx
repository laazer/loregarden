import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type {
  InitiativePlan,
  MilestoneSchedule,
  NodeStatus,
  PlanNode,
  PlannerSnapshot,
} from "../../api/initiativeApi";
import type { TicketState, TicketSummary } from "../../api/types";
import {
  TopbarCrumbs,
  TopbarPageSlot,
  TopbarPageSlotProvider,
} from "../../components/TopbarPageSlot";
import { planQueryKey } from "../../hooks/useInitiativePlanner";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { findUsabilityProblems } from "../../lib/usabilityCheck";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useTicketRefStore } from "../../state/ticketRefStore";
import { useUiStore } from "../../state/uiStore";
import { InitiativePlanPage, InitiativePlanRoute } from "../InitiativePlanPage";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

/**
 * The live initiative's shape, measured 2026-10-02 (read-only): 7 milestones
 * (phases) over 4 workspaces, 84 work items joined by 91 dependency edges, and
 * a critical path that starts with loremaker work outside the initiative.
 */
const LIVE_SHAPE: { slug: string; title: string; items: number; forecast: string | null }[] = [
  { slug: "tinkercg", title: "Card slice", items: 21, forecast: "2026-12-25" },
  { slug: "loregarden", title: "Carry the product", items: 14, forecast: "2026-10-08" },
  { slug: "tinkercg", title: "Private alpha", items: 21, forecast: "2027-01-22" },
  { slug: "tinkercg", title: "Public beta", items: 8, forecast: "2027-01-08" },
  { slug: "tinkercg", title: "Commercial launch", items: 6, forecast: "2027-01-08" },
  { slug: "lore-eden", title: "What's new", items: 6, forecast: "2026-10-03" },
  { slug: "loremaker", title: "Deploy the product", items: 8, forecast: "2027-01-22" },
];

const NODE_STATUSES: NodeStatus[] = ["waiting", "waiting", "ready", "waiting", "running", "waiting"];
const TICKET_STATES: Record<NodeStatus, TicketState> = {
  waiting: "backlog",
  ready: "backlog",
  running: "in_progress",
  needs_person: "backlog",
  blocked: "blocked",
  done: "done",
};

function nodes(): PlanNode[] {
  const out: PlanNode[] = [];
  LIVE_SHAPE.forEach((m, i) => {
    for (let n = 0; n < m.items; n += 1) {
      const status: NodeStatus = i === 0 && n === 0 ? "needs_person" : NODE_STATUSES[n % NODE_STATUSES.length];
      out.push({
        id: `t${i}-${n}`,
        external_id: `${m.slug.slice(0, 3)}-t-${i}-${n}`,
        title: `${m.title} task ${n}`,
        workspace_slug: m.slug,
        state: TICKET_STATES[status],
        status,
        lane: `lane-${n % 5}`,
        milestone_id: `m${i}`,
        step: 1 + (n % 4),
        deps: [],
        waiting_on: status === "waiting" ? ["x"] : [],
        start: null,
        finish: "2026-11-01T00:00:00Z",
        duration_days: 1,
        basis: "agent_time",
        assumed: false,
        critical: n === 1,
        external: false,
      });
    }
  });
  out.push({
    ...out[1],
    id: "outside-1",
    external_id: "lmkr-deployment-primitives-23",
    title: "Deployment primitives",
    milestone_id: null,
    external: true,
    critical: true,
  });
  return out;
}

function milestones(): MilestoneSchedule[] {
  return LIVE_SHAPE.map((m, i) => ({
    id: `m${i}`,
    external_id: `${m.slug.slice(0, 3)}-m-${i}`,
    title: m.title,
    state: "backlog",
    workspace_slug: m.slug,
    work_item_type: "milestone",
    member: false,
    plan_order: i,
    target_date: i === 1 ? "2026-10-05" : null,
    forecast_date: m.forecast,
    planned_date: i === 1 ? "2026-10-05" : null,
    drift_days: i === 1 ? 3 : null,
    status: i === 1 ? "behind" : "unscheduled",
    basis: "agent_time",
    remaining: m.items,
    total: m.items,
    counts: { waiting: m.items - 2, ready: 2 },
    assumed: i === 0 ? 4 : 0,
  }));
}

function plan(overrides: Partial<InitiativePlan> = {}): InitiativePlan {
  return {
    id: "init1",
    external_id: "init-tinkercg-build-1",
    title: "TinkerCG: build and launch",
    description: "A physical card-game platform.",
    state: "backlog",
    mode: "fixed",
    notes: "",
    target_date: null,
    forecast_date: "2027-01-22",
    planned_date: null,
    drift_days: null,
    status: "unscheduled",
    unforecast_milestones: 0,
    milestones: milestones(),
    paces: [
      { workspace_slug: "lore-eden", per_day: null, completed: 0, basis: "none" },
      { workspace_slug: "loregarden", per_day: 2.33, completed: 49, basis: "workspace_throughput" },
      { workspace_slug: "loremaker", per_day: 0.14, completed: 3, basis: "workspace_throughput" },
      { workspace_slug: "tinkercg", per_day: null, completed: 0, basis: "none" },
    ],
    window_days: 21,
    pending_proposal: null,
    nodes: nodes(),
    critical_path: ["outside-1", "t0-1", "t2-1"],
    cyclic: [],
    lanes: ["lane-0", "lane-1", "lane-2", "lane-3", "lane-4"],
    autopilot: {
      enabled: false,
      max_parallel: 3,
      paused_reason: "",
      in_flight: 2,
      next_up: ["t1-2", "t5-2"],
      available: true,
      recent: [],
      stops: [],
      schedule: {},
      stops_at: null,
      next_start: null,
    },
    done_ledger: {
      on_base: [],
      landed_not_on_base: [],
      done_not_landed: [],
      dropped: [],
      open_by_status: {},
      total: 0,
      open_count: 0,
      finished: false,
    },
    drive: { enabled: false, stopped_reason: "", has_thread: false, available: true, last_wake: null },
    friction: { groups: [], incomplete: [], total_loops: 0 },
    // lg-carry-product-896: the outcome roll-up is REQUIRED on the payload, so
    // no caller can read the friction count without the reading beside it. The
    // empty one is the real shipping state (0 wrong results in both windows).
    outcome: {
      groups: [],
      total_results: 0,
      uncovered_by_any_criterion: 0,
      window_days: 21,
      current: {
        friction_records: 0,
        wrong_results: 0,
        uncovered_by_any_criterion: 0,
        abandoned: 0,
      },
      previous: {
        friction_records: 0,
        wrong_results: 0,
        uncovered_by_any_criterion: 0,
        abandoned: 0,
      },
      reading: "not_enough_data",
    },
    generated_at: "2026-10-01T12:00:00Z",
    ...overrides,
  };
}

function boardTickets(): TicketSummary[] {
  return nodes()
    .filter((n) => !n.external)
    .map(
      (n) =>
        ({
          id: n.id,
          external_id: n.external_id,
          title: n.title,
          state: n.state,
          priority: 3,
          workspace_slug: n.workspace_slug,
          work_item_type: "feature",
          parent_ticket_id: n.milestone_id,
          stages: [],
        }) as unknown as TicketSummary,
    );
}

const emptyChat: PlannerSnapshot = {
  initiative_id: "init1",
  messages: [],
  active_turn_id: null,
  runtime: DEFAULT_RUNTIME,
  workspace_slug: "loregarden",
};

function setNarrow(narrow: boolean) {
  window.matchMedia = jest.fn().mockImplementation((query: string) => ({
    matches: narrow && query.includes("max-width"),
    media: query,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
  }));
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/initiatives/init1"]}>
        <TopbarPageSlotProvider>
          <TopbarCrumbs />
          <TopbarPageSlot />
          <Routes>
            <Route path="/initiatives/:initiativeId" element={<InitiativePlanPage initiativeId="init1" />} />
          </Routes>
        </TopbarPageSlotProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function CurrentPath() {
  const location = useLocation();
  return <span data-testid="path">{location.pathname}</span>;
}

function renderRoute(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/initiatives/:initiativeId" element={<InitiativePlanRoute />} />
        </Routes>
        <CurrentPath />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const INIT_UUID = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
const INIT_REF = "init-tinkercg-build-1";

beforeEach(() => {
  jest.clearAllMocks();
  useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: {} });
  setNarrow(false);
  mockApi.initiativePlan.mockResolvedValue(plan());
  mockApi.initiative.mockResolvedValue({
    id: "init1",
    external_id: "init-tinkercg-build-1",
    title: "TinkerCG build",
    description: "",
    state: "in_progress",
    priority: 3,
    milestones: [],
    progress: { resolved: 0, total: 0 },
    workspaces: [],
    autopilot: false,
    agents_running: 0,
    active_tickets: [],
  });
  mockApi.plannerChat.mockResolvedValue(emptyChat);
  mockApi.tickets.mockResolvedValue(boardTickets());
  mockApi.updateInitiativePlan.mockResolvedValue(plan());
  mockApi.chatTurnThinking.mockResolvedValue({ turn_id: "turn1", content: "", answer: "", activity: "", seq: 0 });
});

test("the schedule is one table in phase order, and the page passes the usability check", async () => {
  const { container } = renderPage();

  const table = await screen.findByRole("table", { name: "Milestones in phase order" });
  const rows = within(table).getAllByRole("rowheader");
  expect(rows.map((r) => within(r).getAllByRole("button")[0].textContent)).toEqual(
    milestones().map((m) => `${m.external_id} ${m.title}`),
  );
  expect(within(table).getByLabelText("4 items estimated without a measurement")).toBeInTheDocument();
  expect(findUsabilityProblems(container)).toEqual([]);
});

test("the way back to all initiatives comes before the initiative's title", async () => {
  // The breadcrumb is the way back now: "Initiatives › <title>", the first step
  // a link to the list.
  renderPage();
  const title = await screen.findByRole("heading", { level: 1, name: "TinkerCG: build and launch" });
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  const back = within(crumbs).getByRole("link", { name: "Initiatives" });
  expect(back).toHaveAttribute("href", "/initiatives");
  expect(back.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("a phase opens into the tree of work under it, one level at a time", async () => {
  const tickets = boardTickets();
  tickets.push({ ...tickets[0], id: "t0-0-a", external_id: "tin-t-0-0-a", title: "Card slice subtask", parent_ticket_id: "t0-0" });
  mockApi.tickets.mockResolvedValue(tickets);
  const user = userEvent.setup();
  const { container } = renderPage();

  await user.click(await screen.findByRole("button", { name: "Show the 21 under tin-m-0" }));
  const tree = screen.getByRole("list", { name: "Work under tin-m-0" });
  // Twelve, then the rest on request.
  expect(within(tree).getAllByRole("button", { name: /^tin-t-0-/ })).toHaveLength(12);
  expect(within(tree).queryByText("Card slice subtask")).not.toBeInTheDocument();
  expect(findUsabilityProblems(container)).toEqual([]);
  await user.click(within(tree).getByRole("button", { name: "Show all 21" }));
  expect(within(tree).getAllByRole("button", { name: /^tin-t-0-\d+ / })).toHaveLength(21);

  const subtree = within(tree).getByRole("button", { name: "Show the 1 under tin-t-0-0" });
  await user.click(subtree);
  expect(subtree).toHaveAttribute("aria-expanded", "true");
  expect(within(tree).getByText("Card slice subtask")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Hide the 21 under tin-m-0" }));
  expect(screen.queryByRole("list", { name: "Work under tin-m-0" })).not.toBeInTheDocument();
});

test("a tracked ticket is a phase that names where it lives, and stops being tracked from its row", async () => {
  const tracked = { ...milestones()[1], id: "f780", external_id: "lg-milestone-that-780", work_item_type: "feature" as const, member: true };
  mockApi.initiativePlan.mockResolvedValue(plan({ milestones: [milestones()[0], tracked] }));
  mockApi.initiative.mockResolvedValue({
    id: "init1",
    external_id: "init-tinkercg-build-1",
    title: "TinkerCG build",
    description: "",
    state: "in_progress",
    priority: 3,
    milestones: [
      {
        id: "f780",
        external_id: "lg-milestone-that-780",
        title: tracked.title,
        state: "in_progress",
        workspace_slug: "loregarden",
        work_item_type: "feature",
        member: true,
        home_milestone: "lg-milestone-that-491",
      },
    ],
    progress: { resolved: 0, total: 1 },
    workspaces: ["loregarden"],
    autopilot: false,
    agents_running: 0,
    active_tickets: [],
  });
  mockApi.removeInitiativeMember.mockResolvedValue(undefined);
  const user = userEvent.setup();
  renderPage();

  const table = await screen.findByRole("table", { name: "Milestones in phase order" });
  expect(await within(table).findByText(/tracked feature in lg-milestone-that-491/)).toBeInTheDocument();
  // One table: no second list of the same tickets below it.
  expect(screen.getAllByRole("table")).toHaveLength(1);

  await user.click(within(table).getByRole("button", { name: "Stop tracking lg-milestone-that-780 in this initiative" }));
  await waitFor(() => expect(mockApi.removeInitiativeMember).toHaveBeenCalledWith("init1", "f780"));
  await waitFor(() => expect(mockApi.initiativePlan).toHaveBeenCalledTimes(2));
});

/** The live shape, scheduled: each ticket a day or two, one after another within its phase. */
function scheduledNodes(): PlanNode[] {
  return nodes().map((n, i) => {
    const start = Date.parse("2026-10-02T00:00:00Z") + (i % 21) * 86_400_000;
    return {
      ...n,
      start: new Date(start).toISOString(),
      finish: new Date(start + (1 + (i % 2)) * 86_400_000).toISOString(),
      deps: n.id === "t0-1" ? ["t0-0"] : [],
    };
  });
}

test("the Gantt draws each phase as a span, opens into its work, and passes the usability check", async () => {
  mockApi.initiativePlan.mockResolvedValue(plan({ nodes: scheduledNodes() }));
  const user = userEvent.setup();
  const { container } = renderPage();

  await user.click(await screen.findByRole("tab", { name: "Gantt" }));
  const chart = screen.getByRole("region", { name: "Chart, scrolls sideways through time" });
  const rows = within(chart).getByRole("list", { name: "Phases and their work" });
  // A phase of more than twelve tickets starts folded, its count on the toggle.
  expect(within(rows).getAllByRole("button", { name: /^Show the 21 in / })).toHaveLength(2);
  expect(rows.querySelector(".plan-gantt-label .plan-gantt-name:not(button)")).toHaveTextContent("Outside this initiative");
  expect(findUsabilityProblems(container)).toEqual([]);

  const toggle = within(rows).getByRole("button", { name: "Show the 21 in tin-m-0" });
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(within(rows).getByRole("button", { name: "tin-t-0-1 Card slice task 1" })).toHaveAccessibleDescription(
    /, waiting, on the critical path$/,
  );
  expect(container.querySelectorAll(".plan-gantt-link")).toHaveLength(1);

  await user.click(toggle);
  expect(within(rows).queryByRole("button", { name: "tin-t-0-1 Card slice task 1" })).not.toBeInTheDocument();
  // The prerequisite folds into its phase's row, so the line between the two goes with it.
  expect(container.querySelectorAll(".plan-gantt-link")).toHaveLength(0);

  const day = screen.getByRole("button", { name: "Day" });
  await user.click(day);
  expect(day).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "Week" })).toHaveAttribute("aria-pressed", "false");
});

test("the Gantt filters by id or title, opening the phases it finds work in", async () => {
  mockApi.initiativePlan.mockResolvedValue(plan({ nodes: scheduledNodes() }));
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("tab", { name: "Gantt" }));
  await user.type(screen.getByRole("searchbox", { name: "Filter the chart by id or title" }), "Public beta task 3");
  const rows = screen.getByRole("list", { name: "Phases and their work" });
  expect(within(rows).getAllByRole("listitem")).toHaveLength(2);
  expect(within(rows).getByRole("button", { name: "tin-t-3-3 Public beta task 3" })).toBeInTheDocument();

  await user.clear(screen.getByRole("searchbox", { name: "Filter the chart by id or title" }));
  await user.type(screen.getByRole("searchbox", { name: "Filter the chart by id or title" }), "zzz");
  expect(screen.getByText("Nothing matches “zzz”.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Show everything" }));
  expect(screen.getByRole("list", { name: "Phases and their work" })).toBeInTheDocument();
});

test("with nothing scheduled the Gantt says what would put work on it", async () => {
  renderPage();
  await userEvent.click(await screen.findByRole("tab", { name: "Gantt" }));
  expect(screen.getByText(/Nothing is scheduled yet/)).toBeInTheDocument();
});

test("a target date says it is not saved until Enter, then that it is", async () => {
  const user = userEvent.setup();
  renderPage();

  const field = await screen.findByLabelText("Target date for Public beta");
  await user.type(field, "2026-12-15");
  expect(screen.getAllByText("Press Enter to save").length).toBeGreaterThan(0);
  await user.keyboard("{Enter}");

  await waitFor(() =>
    expect(mockApi.updateInitiativePlan).toHaveBeenCalledWith("init1", {
      targets: [{ ticket_id: "m3", target_date: "2026-12-15" }],
    }),
  );
  expect(await screen.findByText("Saved")).toBeInTheDocument();
});

test("reordering sends the whole phase order and no dates", async () => {
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("button", { name: "Move Card slice later" }));

  expect(mockApi.updateInitiativePlan).toHaveBeenCalledWith("init1", {
    targets: [
      { ticket_id: "m1", plan_order: 0 },
      { ticket_id: "m0", plan_order: 1 },
      { ticket_id: "m2", plan_order: 2 },
      { ticket_id: "m3", plan_order: 3 },
      { ticket_id: "m4", plan_order: 4 },
      { ticket_id: "m5", plan_order: 5 },
      { ticket_id: "m6", plan_order: 6 },
    ],
  });
});

test("a pending proposal shows what moves and is accepted in one click", async () => {
  mockApi.initiativePlan.mockResolvedValue(
    plan({
      pending_proposal: {
        id: "p1",
        source: "draft",
        mode: "rolling",
        rationale: "Beta follows alpha by three weeks.",
        items: [{ ticket_id: "m3", target_date: "2026-12-15" }],
        created_at: "2026-10-01T12:00:00Z",
      },
    }),
  );
  mockApi.resolveScheduleProposal.mockResolvedValue(plan());
  const user = userEvent.setup();
  renderPage();

  const proposal = await screen.findByRole("region", { name: /Drafted schedule/ });
  expect(within(proposal).getByText("Beta follows alpha by three weeks.")).toBeInTheDocument();
  expect(within(proposal).getByRole("rowheader", { name: /Public beta/ })).toBeInTheDocument();
  await user.click(within(proposal).getByRole("button", { name: "Accept" }));

  await waitFor(() => expect(mockApi.resolveScheduleProposal).toHaveBeenCalledWith("init1", "p1", "accept"));
});

test("a drafted schedule opens on its timeline; the changed cells are one click away", async () => {
  mockApi.initiativePlan.mockResolvedValue(
    plan({
      pending_proposal: {
        id: "p1",
        source: "draft",
        mode: null,
        rationale: "",
        items: [{ ticket_id: "m3", target_date: "2026-12-15" }],
        created_at: "2026-10-01T12:00:00Z",
      },
    }),
  );
  const user = userEvent.setup();
  const { container } = renderPage();

  const proposal = await screen.findByRole("region", { name: /Drafted schedule/ });
  expect(within(proposal).getByRole("button", { name: "Timeline" })).toHaveAttribute("aria-pressed", "true");
  const timeline = within(proposal).getByRole("table", { name: "Proposed schedule in phase order" });
  // Every phase is drawn, not only the one that changed.
  expect(within(timeline).getAllByRole("rowheader")).toHaveLength(plan().milestones.length + 1);
  expect(findUsabilityProblems(container)).toEqual([]);

  await user.click(within(proposal).getByRole("button", { name: "Changes only" }));
  expect(within(proposal).queryByRole("table", { name: "Proposed schedule in phase order" })).not.toBeInTheDocument();
  expect(within(proposal).getByRole("columnheader", { name: "Proposed" })).toBeInTheDocument();
});

test("the board is reachable above a pending proposal, and the schedule tab says one is waiting", async () => {
  mockApi.initiativePlan.mockResolvedValue(
    plan({
      pending_proposal: {
        id: "p1",
        source: "draft",
        mode: null,
        rationale: "",
        items: [{ ticket_id: "m3", target_date: "2026-12-15" }],
        created_at: "2026-10-01T12:00:00Z",
      },
    }),
  );
  const user = userEvent.setup();
  renderPage();

  const proposal = await screen.findByRole("region", { name: /Drafted schedule/ });
  const boardTab = screen.getByRole("tab", { name: "Board" });
  expect(boardTab.compareDocumentPosition(proposal) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByRole("tab", { name: /Schedule.*proposal waiting/ })).toBeInTheDocument();

  await user.click(boardTab);
  expect(screen.queryByRole("region", { name: /Drafted schedule/ })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /proposal waiting/ })).toBeInTheDocument();
});

test("the autopilot panel says what waits on a person, what starts next, and what holds the date", async () => {
  mockApi.setAutopilot.mockResolvedValue(plan());
  mockApi.markNeedsPerson.mockResolvedValue(plan());
  const user = userEvent.setup();
  renderPage();

  const panel = await screen.findByRole("region", { name: "Autopilot" });
  expect(within(panel).getByText(/Waiting on a person \(1\)/)).toBeInTheDocument();
  expect(within(panel).getByText(/starts with work outside this initiative/)).toBeInTheDocument();

  await user.click(within(panel).getByRole("button", { name: "Agent can do it" }));
  await waitFor(() => expect(mockApi.markNeedsPerson).toHaveBeenCalledWith("init1", ["t0-0"], false));

  await user.click(within(panel).getByRole("button", { name: "Turn on" }));
  await waitFor(() => expect(mockApi.setAutopilot).toHaveBeenCalledWith("init1", { enabled: true, max_parallel: 3 }));
});

test("one switch: while off, the picked cap is sent with Turn on; while on, it reads Turn off", async () => {
  const on = plan({ autopilot: { ...plan().autopilot, max_parallel: 1, enabled: true } });
  mockApi.setAutopilot.mockResolvedValueOnce(on).mockResolvedValueOnce(plan());
  const user = userEvent.setup();
  renderPage();

  const panel = await screen.findByRole("region", { name: "Autopilot" });
  expect(within(panel).getByText("Off")).toBeInTheDocument();
  const select = within(panel).getByRole("combobox", { name: /Most tickets/ });
  expect(within(panel).queryByRole("button", { name: "Turn off" })).not.toBeInTheDocument();
  await user.selectOptions(select, "1");
  expect(mockApi.setAutopilot).not.toHaveBeenCalled();

  await user.click(within(panel).getByRole("button", { name: "Turn on" }));
  await waitFor(() => expect(mockApi.setAutopilot).toHaveBeenCalledWith("init1", { enabled: true, max_parallel: 1 }));
  const off = await within(panel).findByRole("button", { name: "Turn off" });
  expect(within(panel).queryByRole("button", { name: "Turn on" })).not.toBeInTheDocument();
  expect(within(panel).getByText("On")).toBeInTheDocument();
  expect(select).toHaveValue("1");

  await user.click(off);
  await waitFor(() => expect(mockApi.setAutopilot).toHaveBeenLastCalledWith("init1", { enabled: false }));
});

test("a paused autopilot says why", async () => {
  mockApi.initiativePlan.mockResolvedValue(
    plan({
      autopilot: {
        ...plan().autopilot,
        paused_reason: "3 tickets it started are blocked (tin-t-0-3)",
      },
    }),
  );
  renderPage();

  expect(await screen.findByText(/Stopped itself: 3 tickets it started are blocked/)).toBeInTheDocument();
});

test("the board acts on a selection from one toolbar, and caps long columns", async () => {
  mockApi.startInitiativeWork.mockResolvedValue({
    "t0-2": { status: "queued", detail: "queued", start_hold: null },
    "t0-1": { status: "not_ready", detail: "not ready: waiting", start_hold: null },
  });
  const user = userEvent.setup();
  const { container } = renderPage();

  await user.click(await screen.findByRole("tab", { name: "Board" }));
  expect(await screen.findByText("84 work items")).toBeInTheDocument();
  // The toolbar is there before anything is ticked, so the checkboxes explain themselves.
  const idle = screen.getByRole("toolbar", { name: "Selected tickets" });
  expect(within(idle).getByText(/Tick tickets to move, start, or mark them/)).toBeInTheDocument();
  expect(within(idle).getByRole("button", { name: "Start now" })).toBeDisabled();
  expect(screen.getAllByRole("button", { name: /Show all/ }).length).toBeGreaterThan(0);
  expect(findUsabilityProblems(container)).toEqual([]);

  await user.click(screen.getByRole("checkbox", { name: "Select Card slice task 2" }));
  await user.click(screen.getByRole("checkbox", { name: "Select Card slice task 1" }));
  const toolbar = screen.getByRole("toolbar", { name: "Selected tickets" });
  expect(within(toolbar).getByText("2 selected")).toBeInTheDocument();

  await user.click(within(toolbar).getByRole("button", { name: "Start now" }));
  await waitFor(() => expect(mockApi.startInitiativeWork).toHaveBeenCalledWith("init1", ["t0-2", "t0-1"]));
});

test("Draft schedule asks the planner for a whole schedule straight away when there is none", async () => {
  const unscheduled = plan();
  mockApi.initiativePlan.mockResolvedValue({
    ...unscheduled,
    target_date: null,
    milestones: unscheduled.milestones.map((m) => ({ ...m, target_date: null })),
  });
  mockApi.sendPlannerMessage.mockResolvedValue({ ...emptyChat, active_turn_id: "turn1" });
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("button", { name: "Draft schedule" }));

  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await waitFor(() => expect(mockApi.sendPlannerMessage).toHaveBeenCalledWith("init1", "", "draft"));
});

test("with a schedule set, Draft schedule warns what it replaces before asking", async () => {
  mockApi.sendPlannerMessage.mockResolvedValue({ ...emptyChat, active_turn_id: "turn1" });
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("button", { name: "Draft schedule" }));
  let dialog = screen.getByRole("dialog", { name: "Replace the current schedule?" });
  await user.click(within(dialog).getByRole("button", { name: "Keep the current schedule" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(mockApi.sendPlannerMessage).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "Draft schedule" }));
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Draft schedule" }));
  dialog = screen.getByRole("dialog", { name: "Replace the current schedule?" });
  await user.click(within(dialog).getByRole("button", { name: "Draft a new schedule" }));
  await waitFor(() => expect(mockApi.sendPlannerMessage).toHaveBeenCalledWith("init1", "", "draft"));
});

test("pace mode drops targets and shows where the work will likely land", async () => {
  mockApi.initiativePlan.mockResolvedValue(plan({ mode: "pace", status: "paced" }));
  renderPage();

  const table = await screen.findByRole("table", { name: "Milestones in phase order" });
  expect(within(table).queryByRole("columnheader", { name: "Target" })).not.toBeInTheDocument();
  expect(within(table).getByRole("columnheader", { name: "Likely done" })).toBeInTheDocument();
  expect(screen.queryByLabelText(/^Target date for/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Pace" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("Projected")).toBeInTheDocument();
});

test("the page draws no chat of its own: it opens the omnibar, docked on the right", async () => {
  useUiStore.setState({ copilotOpen: false, utilityDockEdge: "bottom", screenDockEdge: null });
  const { unmount } = renderPage();

  await screen.findByRole("table", { name: "Milestones in phase order" });
  expect(screen.queryByRole("complementary", { name: "Initiative agents" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(useUiStore.getState().copilotOpen).toBe(true);
  expect(useUiStore.getState().screenDockEdge).toBe("right");
  // The operator's saved edge is untouched, and comes back on leaving.
  expect(useUiStore.getState().utilityDockEdge).toBe("bottom");

  unmount();
  expect(useUiStore.getState().screenDockEdge).toBeNull();
});

test("on a narrow screen the omnibar opens where the operator keeps it", async () => {
  setNarrow(true);
  useUiStore.setState({ copilotOpen: false, utilityDockEdge: "bottom", screenDockEdge: null });
  renderPage();

  await screen.findByRole("table", { name: "Milestones in phase order" });
  expect(useUiStore.getState().copilotOpen).toBe(true);
  expect(useUiStore.getState().screenDockEdge).toBeNull();
  expect(screen.queryByRole("tab", { name: "Agents" })).not.toBeInTheDocument();
});

test("choosing a dock edge on the page overrides the page's", () => {
  useUiStore.setState({ utilityDockEdge: "bottom", screenDockEdge: "right" });
  useUiStore.getState().setUtilityDockEdge("bottom");
  expect(useUiStore.getState().screenDockEdge).toBeNull();
});

test("with no milestones there is nothing to plan, and the page says how to get one", async () => {
  mockApi.initiativePlan.mockResolvedValue(
    plan({ milestones: [], nodes: [], critical_path: [], unforecast_milestones: 0, paces: [] }),
  );
  renderPage();

  expect(await screen.findByText(/has no milestones yet/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Draft schedule" })).toBeDisabled();
});

test("a deleted initiative is said to be gone, with a way back", async () => {
  mockApi.initiativePlan.mockRejectedValue(new ApiError(404, "Initiative not found: init1"));
  renderPage();

  expect(await screen.findByRole("alert")).toHaveTextContent("no longer exists");
  expect(screen.getByRole("button", { name: "Back to initiatives" })).toBeInTheDocument();
});

test("a shareable initiative id stays in the address bar, and the plan is fetched by UUID", async () => {
  mockApi.ticket.mockResolvedValue({ id: INIT_UUID, external_id: INIT_REF } as Awaited<ReturnType<typeof api.ticket>>);

  renderRoute(`/initiatives/${INIT_REF}`);

  expect(await screen.findByRole("table", { name: "Milestones in phase order" })).toBeInTheDocument();
  expect(mockApi.ticket).toHaveBeenCalledWith(INIT_REF);
  expect(mockApi.initiativePlan).toHaveBeenCalledWith(INIT_UUID);
  expect(mockApi.initiativePlan).not.toHaveBeenCalledWith(INIT_REF);
  expect(screen.getByTestId("path")).toHaveTextContent(`/initiatives/${INIT_REF}`);
});

test("a UUID initiative address is swapped for the shareable id", async () => {
  mockApi.ticket.mockResolvedValue({ id: INIT_UUID, external_id: INIT_REF } as Awaited<ReturnType<typeof api.ticket>>);

  renderRoute(`/initiatives/${INIT_UUID}`);

  await waitFor(() => expect(screen.getByTestId("path")).toHaveTextContent(`/initiatives/${INIT_REF}`));
  expect(await screen.findByRole("table", { name: "Milestones in phase order" })).toBeInTheDocument();
  expect(mockApi.initiativePlan).toHaveBeenCalledWith(INIT_UUID);
});

/**
 * lg-milestone-that-2187 R2 (AC1, AC4, AC5, UX1(c), UX2, UX3) — a failed 30s
 * poll over a plan already on screen.
 *
 * This page is in scope because AC1 is literally false without it. AC1 promises
 * that "a failed 30s poll over a board already on screen keeps the work items,
 * the milestone filter and the selection" — and `milestoneFilter`,
 * `workspaceFilter`, `selected` and `expanded` are `useState` INSIDE
 * `InitiativeBoard`. The page polls the same initiative at 30s and renders its
 * own `plan.isError` branch above the body that mounts the board, so the same
 * failed tick unmounts the board and destroys all four. Fixing the board alone
 * leaves AC1 unmet (spec D5); R2-2 is the assertion that makes it true.
 *
 * `notFound` wins over the stale notice (spec D10). A 404 means the initiative
 * is gone, and holding its stale rows on screen under "may be out of date"
 * tells the operator the opposite of the truth — so the 404 pane renders even
 * when `plan.data` is present. That is the one place the pane beats content,
 * and R2-3 pins it.
 */

/**
 * Make every plan read from here on reject.
 *
 * A switch after the first read rather than `mockResolvedValueOnce` +
 * `mockRejectedValue`: react-query issues more than one read on mount, and the
 * extra one silently consumes a `…Once` queue — failing the test at its first
 * `findBy` rather than at the assertion it is about.
 */
function failNextPlanRead(error: unknown) {
  mockApi.initiativePlan.mockRejectedValue(error);
}

const PLAN_REASON = "the plan endpoint did not answer";
const PLAN_LEAD = "This plan may be out of date — the last refresh failed.";

/** The page's own 30s poll, with no timer. `refetchInterval: 30_000` fires exactly this. */
function renderPollingPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/initiatives/init1"]}>
        <TopbarPageSlotProvider>
          <TopbarCrumbs />
          <TopbarPageSlot />
          <Routes>
            <Route path="/initiatives/:initiativeId" element={<InitiativePlanPage initiativeId="init1" />} />
          </Routes>
        </TopbarPageSlotProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return {
    ...result,
    poll: () =>
      act(async () => {
        await client.refetchQueries({ queryKey: planQueryKey("init1") });
        // query-core writes the error into the cache synchronously, but the
        // subscribed component's render lands a tick later, so a poll that
        // returned as soon as the refetch settled would let a SYNCHRONOUS
        // assertion read the pre-failure DOM and pass under an implementation
        // that never renders the notice at all. Flushing a macrotask inside
        // `act` makes the poll deterministic, which is what lets the negative
        // assertions below ("no alert", "no empty state") be trustworthy.
        await new Promise((resolve) => setTimeout(resolve, 0));
      }),
  };
}

describe("a failed 30s poll over a plan already on screen", () => {
  test("R2-1 — keeps the plan body and reports the failed read as one polite notice", async () => {
    mockApi.initiativePlan.mockResolvedValue(plan());

    const { poll } = renderPollingPage();
    await screen.findByRole("table", { name: "Milestones in phase order" });

    failNextPlanRead(new Error(PLAN_REASON));

    await poll();

    expect(screen.getByRole("table", { name: "Milestones in phase order" })).toBeInTheDocument();
    const notice = screen.getByTestId("plan-refresh-failed");
    expect(screen.getAllByTestId("plan-refresh-failed")).toHaveLength(1);
    expect(notice).toHaveAttribute("role", "status");
    expect(notice).toHaveTextContent(PLAN_LEAD);
    expect(notice).toHaveTextContent(`${PLAN_REASON}.`);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText(/The plan could not be loaded/)).toBeNull();
  });

  test("R2-2 — the board is not unmounted: its milestone filter and ticked ticket both survive", async () => {
    // The assertion that makes AC1 true. Both pieces of state live inside
    // InitiativeBoard, so their survival IS "the board was not remounted".
    mockApi.initiativePlan.mockResolvedValue(plan());
    const user = userEvent.setup();

    const { poll } = renderPollingPage();
    await user.click(await screen.findByRole("tab", { name: "Board" }));
    await screen.findByText("84 work items");
    await user.selectOptions(
      screen.getByRole("combobox", { name: "Filter the board by milestone" }),
      "m0",
    );
    await user.click(screen.getByRole("checkbox", { name: "Select Card slice task 2" }));
    expect(screen.getByText("1 selected")).toBeInTheDocument();

    failNextPlanRead(new Error(PLAN_REASON));

    await poll();

    expect(screen.getByRole("combobox", { name: "Filter the board by milestone" })).toHaveValue("m0");
    expect(screen.getByRole("checkbox", { name: "Select Card slice task 2" })).toBeChecked();
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    expect(screen.getByTestId("plan-refresh-failed")).toBeInTheDocument();
  });

  test("R2-3 — a 404 on the second read says the initiative is gone, over the data it still holds (D10)", async () => {
    // `notFound` is evaluated BEFORE any data check. Holding stale rows under
    // "may be out of date" when the initiative has been deleted tells the
    // operator the opposite of the truth, so this is the one place the pane
    // beats present content.
    mockApi.initiativePlan.mockResolvedValue(plan());

    const { poll } = renderPollingPage();
    await screen.findByRole("table", { name: "Milestones in phase order" });

    failNextPlanRead(new ApiError(404, "Initiative not found: init1"));

    await poll();

    expect(await screen.findByRole("alert")).toHaveTextContent("no longer exists");
    expect(screen.getByRole("button", { name: "Back to initiatives" })).toBeInTheDocument();
    expect(screen.queryByTestId("plan-refresh-failed")).toBeNull();
    expect(screen.queryByRole("table", { name: "Milestones in phase order" })).toBeNull();
  });

  test("R2-5 — leaves focus where the operator left it across the failed poll (UX3(d))", async () => {
    mockApi.initiativePlan.mockResolvedValue(plan());

    const { poll } = renderPollingPage();
    await screen.findByRole("table", { name: "Milestones in phase order" });
    const tab = screen.getByRole("tab", { name: "Board" });
    tab.focus();
    const before = document.activeElement;

    failNextPlanRead(new Error(PLAN_REASON));

    await poll();

    expect(screen.getByTestId("plan-refresh-failed")).toBeInTheDocument();
    expect(document.activeElement).toBe(before);
  });

  test("UX2(e) — the notice is the first child of .plan-main, above the heading", async () => {
    mockApi.initiativePlan.mockResolvedValue(plan());

    const { container, poll } = renderPollingPage();
    await screen.findByRole("table", { name: "Milestones in phase order" });

    failNextPlanRead(new Error(PLAN_REASON));

    await poll();

    const main = container.querySelector(".plan-main");
    const notice = screen.getByTestId("plan-refresh-failed");
    expect(main?.firstElementChild).toBe(notice);
    const heading = container.querySelector(".plan-heading");
    expect(notice.compareDocumentPosition(heading!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("a plan read that had nothing to lose", () => {
  test("R2-4 — a first-load failure keeps today's pane, copy and Retry", async () => {
    mockApi.initiativePlan.mockRejectedValue(new ApiError(502, PLAN_REASON));

    renderPollingPage();

    const pane = await screen.findByRole("alert");
    expect(pane).toHaveTextContent("The plan could not be loaded");
    expect(pane).toHaveTextContent(PLAN_REASON);
    expect(within(pane).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.queryByTestId("plan-refresh-failed")).toBeNull();
  });

  test("R2-4 — Retry does not unmount the pane into the skeleton, and the reason stays on screen", async () => {
    // AC4. query-core clears `error` and returns a failed-with-no-data query to
    // `status: "pending"` on `refetch()`, so a branch guarded on raw `isError`
    // drops the operator into the two-skeleton pane and takes the reason with
    // it (lg-milestone-that-1435's defect).
    mockApi.initiativePlan.mockRejectedValue(new Error(PLAN_REASON));
    const user = userEvent.setup();

    renderPollingPage();
    const pane = await screen.findByRole("alert");

    // Held in flight: the hold has to outlive `refetch()`'s return to pending.
    let settle!: (value: InitiativePlan) => void;
    mockApi.initiativePlan.mockReturnValue(
      new Promise<InitiativePlan>((resolve) => {
        settle = resolve;
      }),
    );
    await user.click(within(pane).getByRole("button", { name: "Retry" }));

    expect(screen.getByRole("alert")).toHaveTextContent(PLAN_REASON);
    expect(screen.queryByLabelText("Loading the plan")).toBeNull();

    await act(async () => {
      settle(plan());
    });
    expect(
      await screen.findByRole("table", { name: "Milestones in phase order" }),
    ).toBeInTheDocument();
  });

  test("R2-4 — Retry's busy state is the operator's own click, never the background poll (UX3(c))", async () => {
    // Sibling lg-milestone-that-2196's defect, which must not be newly shipped
    // here: keyed to raw `isFetching` this pane's one control would go disabled
    // and read "Retrying…" every 30 seconds for the poll.
    mockApi.initiativePlan.mockRejectedValue(new Error(PLAN_REASON));
    const user = userEvent.setup();

    renderPollingPage();
    const pane = await screen.findByRole("alert");

    let rejectClick!: (error: unknown) => void;
    mockApi.initiativePlan.mockReturnValue(
      new Promise<InitiativePlan>((_, reject) => {
        rejectClick = reject;
      }),
    );
    await user.click(within(pane).getByRole("button", { name: "Retry" }));

    const busy = within(screen.getByRole("alert")).getByRole("button");
    expect(busy).toHaveTextContent("Retrying…");
    expect(busy).toBeDisabled();

    await act(async () => {
      rejectClick(new Error(PLAN_REASON));
    });
    await waitFor(() =>
      expect(within(screen.getByRole("alert")).getByRole("button", { name: "Retry" })).toBeEnabled(),
    );
  });
});
