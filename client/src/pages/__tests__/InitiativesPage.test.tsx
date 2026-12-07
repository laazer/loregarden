import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api, type InitiativeMilestone, type InitiativeView, type SubtreeAutopilot } from "../../api/client";
import { useReaderStore } from "../../state/readerStore";
import { InitiativesPage } from "../InitiativesPage";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

function milestone(overrides: Partial<InitiativeMilestone> = {}): InitiativeMilestone {
  return {
    id: "m1",
    external_id: "lor-m-1",
    title: "Backend half",
    state: "done",
    workspace_slug: "loregarden",
    work_item_type: "milestone",
    member: false,
    home_milestone: "",
    ...overrides,
  };
}

function initiative(overrides: Partial<InitiativeView> = {}): InitiativeView {
  return {
    id: "i1",
    external_id: "init-auth-1",
    title: "Auth migration",
    description: "",
    state: "in_progress",
    priority: 3,
    milestones: [milestone()],
    progress: { resolved: 1, total: 2 },
    workspaces: ["loregarden"],
    autopilot: false,
    agents_running: 0,
    active_tickets: [],
    ...overrides,
  };
}

function pilot(autopilot: Partial<SubtreeAutopilot["autopilot"]> = {}, overrides: Partial<SubtreeAutopilot> = {}): SubtreeAutopilot {
  return {
    root_id: "i1",
    autopilot: {
      enabled: false,
      max_parallel: 3,
      paused_reason: "",
      in_flight: 0,
      next_up: [],
      available: true,
      recent: [],
      stops: [],
      schedule: {},
      stops_at: null,
      next_start: null,
      ...autopilot,
    },
    total_items: 4,
    open_items: 3,
    next_up: [],
    waiting_on_person: [],
    blocked: [],
    running_above: null,
    also_driven_by: [],
    ...overrides,
  };
}

function renderPage(url = "/initiatives") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[url]}>
        <InitiativesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.attachableMilestones.mockResolvedValue([]);
  mockApi.ticketAutopilot.mockResolvedValue(pilot());
});

test("an empty list says what an initiative is and offers to create one", async () => {
  mockApi.initiatives.mockResolvedValue([]);
  mockApi.createInitiative.mockResolvedValue({} as never);
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("button", { name: "create an empty one" }));
  await user.type(screen.getByRole("textbox", { name: "Title" }), "  Q4 goal ");
  await user.click(screen.getByRole("button", { name: "Create initiative" }));

  await waitFor(() =>
    expect(mockApi.createInitiative).toHaveBeenCalledWith({ title: "Q4 goal", description: "" }),
  );
  expect(mockApi.setMilestoneInitiative).not.toHaveBeenCalled();
});

test("milestones with no initiative are listed by workspace, finished ones hidden", async () => {
  mockApi.initiatives.mockResolvedValue([]);
  mockApi.attachableMilestones.mockResolvedValue([
    milestone({ id: "a", title: "Open loregarden work", state: "in_progress" }),
    milestone({ id: "b", title: "Open blobert work", state: "backlog", workspace_slug: "blobert" }),
    milestone({ id: "c", title: "Finished work", state: "done" }),
  ]);
  const user = userEvent.setup();
  renderPage();

  expect(await screen.findByRole("heading", { name: "blobert" })).toBeInTheDocument();
  expect(screen.getByText("Open loregarden work")).toBeInTheDocument();
  expect(screen.queryByText("Finished work")).not.toBeInTheDocument();

  await user.click(screen.getByRole("checkbox", { name: /Show finished/ }));

  expect(screen.getByText("Finished work")).toBeInTheDocument();
});

test("ticked milestones are attached to the initiative created from them", async () => {
  mockApi.initiatives.mockResolvedValue([]);
  mockApi.attachableMilestones.mockResolvedValue([
    milestone({ id: "a", title: "Server half", state: "in_progress" }),
    milestone({ id: "b", title: "Client half", state: "backlog", workspace_slug: "blobert" }),
  ]);
  mockApi.createInitiative.mockResolvedValue({ id: "new-init" } as never);
  mockApi.setMilestoneInitiative.mockResolvedValue({} as never);
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("checkbox", { name: /Server half/ }));
  await user.click(screen.getByRole("checkbox", { name: /Client half/ }));
  await user.click(screen.getByRole("button", { name: "Group 2 into initiative" }));
  expect(screen.getByText("Attaches 2 milestones")).toBeInTheDocument();
  await user.type(screen.getByRole("textbox", { name: "Title" }), "Auth");
  await user.click(screen.getByRole("button", { name: "Create initiative" }));

  await waitFor(() => expect(mockApi.setMilestoneInitiative).toHaveBeenCalledTimes(2));
  expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("a", "new-init");
  expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("b", "new-init");
});

test("an initiative shows its milestones across workspaces with progress", async () => {
  mockApi.initiatives.mockResolvedValue([
    initiative({
      milestones: [milestone(), milestone({ id: "m2", title: "Client half", workspace_slug: "blobert", state: "backlog" })],
      workspaces: ["blobert", "loregarden"],
    }),
  ]);
  renderPage();

  expect(await screen.findByRole("heading", { name: "Auth migration" })).toBeInTheDocument();
  expect(screen.getByText("blobert")).toBeInTheDocument();
  expect(screen.getByRole("progressbar", { name: "Auth migration progress" })).toHaveAttribute(
    "aria-valuenow",
    "50",
  );
  // Deleting is refused while milestones are attached; the server would refuse it too.
  expect(screen.getByRole("button", { name: "Delete initiative" })).toBeDisabled();
});

/** jsdom lays nothing out; give the brief the heights a browser would. */
function layOutBrief(scrollHeight: number, clientHeight: number) {
  jest.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(scrollHeight);
  jest.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(clientHeight);
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("a markdown brief renders as structure, clamped, and the rest opens in the reader", async () => {
  layOutBrief(400, 58);
  const brief = [
    "Ship **one login** across workspaces.",
    "",
    "| Milestone | Contributes |",
    "|---|---|",
    "| `lg-auth-1` | Sessions |",
    "",
    "Background. ".repeat(60),
  ].join("\n");
  mockApi.initiatives.mockResolvedValue([initiative({ description: brief })]);
  renderPage();

  expect(await screen.findByRole("table")).toBeInTheDocument();
  expect(screen.getByText("one login").tagName).toBe("STRONG");
  expect(screen.queryByText(/\*\*one login\*\*/)).not.toBeInTheDocument();
  const more = screen.getByRole("button", { name: "Read the brief for Auth migration" });
  expect(more).toHaveTextContent("Read brief");
  await userEvent.setup().click(more);
  expect(useReaderStore.getState().document).toMatchObject({ title: "Auth migration", subtitle: "init-auth-1", content: brief });
});

test("a brief that fits in three lines offers nothing more to read", async () => {
  layOutBrief(40, 58);
  mockApi.initiatives.mockResolvedValue([initiative({ description: "Ship one login across workspaces." })]);
  renderPage();

  expect(await screen.findByText("Ship one login across workspaces.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Read the brief/ })).not.toBeInTheDocument();
});

test("attach and detach reparent the milestone", async () => {
  mockApi.initiatives.mockResolvedValue([initiative()]);
  mockApi.attachableMilestones.mockResolvedValue([
    milestone({ id: "free", title: "Loose milestone", workspace_slug: "blobert" }),
  ]);
  mockApi.setMilestoneInitiative.mockResolvedValue({} as never);
  const user = userEvent.setup();
  renderPage();

  const picker = await screen.findByRole("combobox", { name: "Milestone to attach to Auth migration" });
  await waitFor(() => expect(screen.getByRole("option", { name: /Loose milestone/ })).toBeInTheDocument());
  await user.selectOptions(picker, "free");
  await user.click(screen.getByRole("button", { name: "Attach" }));
  await waitFor(() => expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("free", "i1"));

  // Detach lives in the row's menu, not on the row.
  expect(screen.queryByRole("button", { name: /Detach/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "lor-m-1 actions" }));
  await user.click(screen.getByRole("menuitem", { name: "Detach from this initiative" }));
  await waitFor(() => expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("m1", null));
});

test("a detach in flight replaces the row's menu, so it cannot fire twice", async () => {
  mockApi.initiatives.mockResolvedValue([initiative()]);
  mockApi.setMilestoneInitiative.mockReturnValue(new Promise(() => {}));
  const user = userEvent.setup();
  renderPage();

  await user.click(await screen.findByRole("button", { name: "lor-m-1 actions" }));
  await user.click(screen.getByRole("menuitem", { name: "Detach from this initiative" }));

  expect(await screen.findByRole("status")).toHaveTextContent("Detaching…");
  expect(screen.queryByRole("button", { name: "lor-m-1 actions" })).not.toBeInTheDocument();
  expect(mockApi.setMilestoneInitiative).toHaveBeenCalledTimes(1);
});

test("a failed load says so instead of showing the empty state", async () => {
  mockApi.initiatives.mockRejectedValue(new Error("boom"));
  renderPage();

  expect(await screen.findByRole("alert")).toHaveTextContent("Initiatives could not be loaded");
  expect(screen.queryByRole("button", { name: "Create the first initiative" })).not.toBeInTheDocument();
});

describe("a sprint-style initiative", () => {
  const sprint = () =>
    initiative({
      id: "s1",
      title: "Sprint Oct 3",
      milestones: [milestone({ id: "f1", title: "Drag nodes", work_item_type: "feature", state: "in_progress" })],
    });

  test("moves a feature back to a milestone in its workspace, done ones included", async () => {
    mockApi.initiatives.mockResolvedValue([sprint()]);
    mockApi.attachableMilestones.mockResolvedValue([
      milestone({ id: "m9", external_id: "lg-m9", title: "Canvas", state: "done" }),
      milestone({ id: "x1", external_id: "lor-x-1", title: "Elsewhere", workspace_slug: "lore-eden" }),
    ]);
    mockApi.setMilestoneInitiative.mockResolvedValue({} as never);
    const user = userEvent.setup();
    renderPage();

    const move = await screen.findByRole("combobox", { name: "Move Drag nodes to a milestone" });
    expect(within(move).queryByText(/Elsewhere/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Detach Drag nodes/ })).not.toBeInTheDocument();
    await user.selectOptions(move, "lg-m9 — Canvas (done)");
    await waitFor(() => expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("f1", "m9"));
  });

  test("finds open work by search and adds it to the sprint", async () => {
    mockApi.initiatives.mockResolvedValue([sprint()]);
    mockApi.initiativeAddableWork.mockResolvedValue([
      {
        ...milestone({ id: "f2", external_id: "lg-f2", title: "Zoom nodes", work_item_type: "feature" }),
        from_milestone: "lg-m9",
        cost: 2,
      },
    ]);
    mockApi.setMilestoneInitiative.mockResolvedValue({} as never);
    const user = userEvent.setup();
    renderPage();

    await user.type(await screen.findByRole("searchbox", { name: "Add a feature or bug to this sprint" }), "nodes");
    const add = await screen.findByRole("button", { name: "Add lg-f2 to Sprint Oct 3" });
    expect(screen.getByText("leaves lg-m9")).toBeInTheDocument();
    expect(mockApi.initiativeAddableWork).toHaveBeenCalledWith("s1", "nodes");
    await user.click(add);
    await waitFor(() => expect(mockApi.setMilestoneInitiative).toHaveBeenCalledWith("f2", "s1"));
  });
});

describe("an initiative at volume", () => {
  /** The Pre-TinkerCG shape: tracked members spread over many home milestones, a few open. */
  function trackedWork(count: number, homes: number): InitiativeMilestone[] {
    return Array.from({ length: count }, (_, n) =>
      milestone({
        id: `t${n}`,
        external_id: `lg-feat-${n}`,
        title: `Feature ${n}`,
        work_item_type: "feature",
        member: true,
        home_milestone: `lg-home-${n % homes}`,
        state: n === 0 ? "blocked" : n === 1 ? "in_progress" : n % 10 === 9 ? "done" : "backlog",
      }),
    );
  }

  test("groups rows by home milestone, opening only the groups with work in flight", async () => {
    const rows = trackedWork(40, 8);
    mockApi.initiatives.mockResolvedValue([initiative({ milestones: rows })]);
    const user = userEvent.setup();
    renderPage();

    const list = await screen.findByRole("list", { name: "Auth migration by milestone" });
    // 36 open rows over 8 homes; the 4 done ones wait behind the toggle.
    expect(within(list).getAllByRole("group")).toHaveLength(8);
    expect(screen.getByRole("status")).toHaveTextContent("8 groups");
    // lg-home-0 holds the blocked row and lg-home-1 the in-progress one: both open, first.
    const [first, second] = within(list).getAllByRole("group");
    expect(first).toHaveTextContent(/lg-home-05 items1 blocked/);
    expect(within(first).getByRole("button", { name: /lg-feat-0/ })).toBeInTheDocument();
    expect(second).toHaveTextContent(/lg-home-14 items1 in progress/);
    // A group with nothing in flight is collapsed: its rows are not rendered at all,
    // so only lg-home-0's 5 and lg-home-1's 4 open rows are on the page.
    expect(screen.queryByRole("button", { name: /lg-feat-2 Feature 2$/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^lg-feat-\d+ Feature \d+$/ })).toHaveLength(9);
    // Grouped rows don't repeat "Tracked" or their home on every line.
    expect(screen.queryByText("Tracked")).not.toBeInTheDocument();
    expect(screen.queryByText(/in lg-home-0/)).not.toBeInTheDocument();
    // Fewer than 50 rows: no filter.
    expect(screen.queryByRole("searchbox", { name: /Filter/ })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show 4 resolved" }));
    expect(screen.getByRole("button", { name: "Hide 4 resolved" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(list).getByText("lg-home-2"));
    expect(screen.getByRole("button", { name: /lg-feat-2 Feature 2$/ })).toBeInTheDocument();
  });

  test("a card past fifty rows gets a filter that opens the groups it matches", async () => {
    const rows = trackedWork(157, 36);
    mockApi.initiatives.mockResolvedValue([initiative({ milestones: rows })]);
    const user = userEvent.setup();
    renderPage();

    const filter = await screen.findByRole("searchbox", { name: "Filter Auth migration by id, title or milestone" });
    // 36 groups: the two with work in flight plus the ten largest quiet ones; the rest wait.
    const list = screen.getByRole("list", { name: "Auth migration by milestone" });
    expect(within(list).getAllByRole("group")).toHaveLength(12);
    const more = screen.getByRole("button", { name: "Show 24 more milestones" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    await user.click(more);
    expect(within(list).getAllByRole("group")).toHaveLength(36);
    expect(screen.getByRole("button", { name: "Show fewer milestones" })).toHaveAttribute("aria-expanded", "true");

    fireEvent.change(filter, { target: { value: "feature 15" } });
    // "Feature 15" and "Feature 150"–"Feature 156": the done one (159 would be) is hidden.
    expect(screen.getByRole("status")).toHaveTextContent("8 of 157 match");
    for (const n of [15, 150, 151, 152, 153, 154, 155, 156]) {
      expect(screen.getByRole("button", { name: new RegExp(`lg-feat-${n} Feature ${n}$`) })).toBeInTheDocument();
    }

    fireEvent.change(filter, { target: { value: "lg-home-35" } });
    expect(within(screen.getByRole("list", { name: "Auth migration by milestone" })).getAllByRole("group")).toHaveLength(1);

    fireEvent.change(filter, { target: { value: "nothing like this" } });
    expect(screen.getByText(/Nothing here matches “nothing like this”/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear the filter" }));
    expect(filter).toHaveValue("");
    expect(screen.getByRole("status")).toHaveTextContent("36 groups");
  });

  test("a card whose every row is resolved says so instead of showing nothing", async () => {
    const rows = trackedWork(20, 4).map((m) => ({ ...m, state: "done" as const }));
    mockApi.initiatives.mockResolvedValue([initiative({ milestones: rows })]);
    renderPage();

    expect(await screen.findByText("All 20 are resolved.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show 20 resolved" })).toBeInTheDocument();
  });

  test("a long list of attached milestones stays flat: one group would only add a heading", async () => {
    const rows = Array.from({ length: 14 }, (_, n) =>
      milestone({ id: `m${n}`, external_id: `lg-m-${n}`, title: `Milestone ${n}`, state: "backlog" }),
    );
    mockApi.initiatives.mockResolvedValue([initiative({ milestones: rows })]);
    renderPage();

    expect(await screen.findByRole("button", { name: "lg-m-13 actions" })).toBeInTheDocument();
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^lg-m-\d+ actions$/ })).toHaveLength(14);
  });
});

describe("several initiatives", () => {
  const quiet = initiative({
    id: "q",
    external_id: "init-quiet-1",
    title: "Quiet backlog",
    state: "backlog",
    priority: 1,
    milestones: [milestone({ id: "qm", title: "Someday", state: "backlog" })],
    progress: { resolved: 0, total: 1 },
  });
  const busy = initiative({
    id: "b",
    external_id: "init-busy-2",
    title: "Busy rollout",
    priority: 3,
    milestones: [
      milestone({ id: "bm1", title: "Rolling now", state: "in_progress" }),
      milestone({ id: "bm2", title: "Stuck part", state: "blocked" }),
    ],
    progress: { resolved: 0, total: 2 },
  });
  // More in flight than `busy`, but nothing blocked: blocked work still sorts first.
  const rush = initiative({
    id: "r",
    external_id: "init-rush-4",
    title: "Rush job",
    priority: 2,
    milestones: [
      milestone({ id: "rm1", title: "Rush one", state: "in_progress" }),
      milestone({ id: "rm2", title: "Rush two", state: "in_progress" }),
      milestone({ id: "rm3", title: "Rush three", state: "in_progress" }),
    ],
    progress: { resolved: 0, total: 3 },
  });
  const done = initiative({
    id: "d",
    external_id: "init-done-3",
    title: "Shipped thing",
    state: "done",
    priority: 0,
    milestones: [milestone({ id: "dm", title: "Shipped half", state: "done" })],
    progress: { resolved: 1, total: 1 },
  });

  test("lists every initiative in one table, blocked work first, and opens only that one's card", async () => {
    mockApi.initiatives.mockResolvedValue([quiet, done, rush, busy]);
    renderPage();

    const table = await screen.findByRole("table", { name: /Initiatives/ });
    const names = within(table)
      .getAllByRole("button")
      .filter((b) => b.hasAttribute("aria-expanded"))
      .map((b) => b.textContent);
    expect(names).toEqual([
      "init-busy-2Busy rollout",
      "init-rush-4Rush job",
      "init-quiet-1Quiet backlog",
      "init-done-3Shipped thing",
    ]);
    expect(within(table).getByRole("row", { name: /Busy rollout/ })).toHaveTextContent("1 blocked · 1 in progress");

    expect(screen.getAllByRole("article")).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Busy rollout" })).toBeInTheDocument();
    expect(within(table).getByRole("button", { name: /^init-busy-2/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.queryByRole("heading", { name: "Quiet backlog" })).not.toBeInTheDocument();
  });

  test("each row says whether its autopilot is on, how many agents run, and on which ticket", async () => {
    const moving = initiative({
      ...busy,
      autopilot: true,
      agents_running: 3,
      active_tickets: [
        { id: "t-1", external_id: "lor-t-1", title: "Wire the login form" },
        { id: "t-2", external_id: "lor-t-2", title: "Rotate the keys" },
        { id: "t-3", external_id: "lor-t-3", title: "Drop the old table" },
      ],
    });
    mockApi.initiatives.mockResolvedValue([quiet, moving]);
    renderPage();

    const table = await screen.findByRole("table", { name: /Initiatives/ });
    expect(within(table).getByRole("columnheader", { name: "Agents" })).toHaveClass("initiative-num");
    const busyRow = within(table).getByRole("row", { name: /Busy rollout/ });
    expect(within(busyRow).getByText("On")).toBeInTheDocument();
    expect(within(busyRow).getByText("3")).toHaveClass("initiative-num");
    const link = within(busyRow).getByRole("link", { name: /lor-t-1 Wire the login form/ });
    expect(link).toHaveAttribute("href", expect.stringContaining("t-1"));
    expect(within(busyRow).getByText("+2")).toHaveAttribute("title", "lor-t-2, lor-t-3");

    // Idle says so in words, never a blank cell.
    const quietRow = within(table).getByRole("row", { name: /Quiet backlog/ });
    expect(within(quietRow).getByText("Off")).toBeInTheDocument();
    expect(within(quietRow).getByText("0")).toBeInTheDocument();
    expect(within(quietRow).getByText("None")).toBeInTheDocument();
    expect(within(quietRow).queryByRole("link")).not.toBeInTheDocument();
  });

  test("a row turns its autopilot on and off in place, keeping its saved cap", async () => {
    mockApi.initiatives.mockResolvedValue([quiet, initiative({ ...busy, autopilot: true })]);
    mockApi.setTicketAutopilot.mockResolvedValue(pilot());
    const user = userEvent.setup();
    renderPage();

    const table = await screen.findByRole("table", { name: /Initiatives/ });
    const loads = mockApi.initiatives.mock.calls.length;
    await user.click(within(table).getByRole("button", { name: "Turn on the autopilot for Quiet backlog" }));
    expect(mockApi.setTicketAutopilot).toHaveBeenCalledWith("q", { enabled: true });
    await waitFor(() => expect(mockApi.initiatives.mock.calls.length).toBeGreaterThan(loads));

    await user.click(within(table).getByRole("button", { name: "Turn off the autopilot for Busy rollout" }));
    expect(mockApi.setTicketAutopilot).toHaveBeenLastCalledWith("b", { enabled: false });
    // Opening a row is still its name, not the switch.
    expect(screen.getByRole("heading", { name: "Busy rollout" })).toBeInTheDocument();
  });

  test("a finished initiative offers no Turn on, but one still running can be turned off", async () => {
    mockApi.initiatives.mockResolvedValue([busy, done, initiative({ ...done, id: "d2", title: "Shipped but on", autopilot: true })]);
    renderPage();

    const table = await screen.findByRole("table", { name: /Initiatives/ });
    expect(within(table).queryByRole("button", { name: "Turn on the autopilot for Shipped thing" })).not.toBeInTheDocument();
    expect(within(table).getByRole("button", { name: "Turn off the autopilot for Shipped but on" })).toBeEnabled();
  });

  test("a row's switch disables every row's switch while it saves", async () => {
    mockApi.initiatives.mockResolvedValue([quiet, busy]);
    mockApi.setTicketAutopilot.mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderPage();

    const table = await screen.findByRole("table", { name: /Initiatives/ });
    await user.click(within(table).getByRole("button", { name: "Turn on the autopilot for Quiet backlog" }));

    expect(within(table).getByRole("button", { name: "Turn on the autopilot for Quiet backlog" })).toBeDisabled();
    expect(within(table).getByRole("button", { name: "Turn on the autopilot for Busy rollout" })).toBeDisabled();
    expect(mockApi.setTicketAutopilot).toHaveBeenCalledTimes(1);
  });

  test("choosing a row swaps the open card", async () => {
    mockApi.initiatives.mockResolvedValue([quiet, busy]);
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: /^init-quiet-1/ }));

    expect(screen.getAllByRole("article")).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Quiet backlog" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^init-quiet-1/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: /^init-busy-2/ })).toHaveAttribute("aria-expanded", "false");
  });

  test("the URL names the open card, and an unknown name falls back to the top row", async () => {
    mockApi.initiatives.mockResolvedValue([quiet, busy]);
    const first = renderPage("/initiatives?open=init-quiet-1");
    expect(await screen.findByRole("heading", { name: "Quiet backlog" })).toBeInTheDocument();
    first.unmount();

    renderPage("/initiatives?open=init-gone-9");
    expect(await screen.findByRole("heading", { name: "Busy rollout" })).toBeInTheDocument();
  });

  test("a lone initiative shows its card with no overview table", async () => {
    mockApi.initiatives.mockResolvedValue([busy]);
    renderPage();

    expect(await screen.findByRole("heading", { name: "Busy rollout" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  test("a lone initiative's card says what the table would: agents and active ticket", async () => {
    mockApi.initiatives.mockResolvedValue([
      initiative({
        ...busy,
        autopilot: true,
        agents_running: 2,
        active_tickets: [
          { id: "t-1", external_id: "lor-t-1", title: "Wire the login form" },
          { id: "t-2", external_id: "lor-t-2", title: "Rotate the keys" },
        ],
      }),
    ]);
    renderPage();

    const activity = await screen.findByLabelText("Busy rollout activity");
    const value = (term: string) => within(activity).getByText(term).nextElementSibling;
    expect(within(activity).queryByText("Autopilot")).not.toBeInTheDocument();
    expect(value("Agents")).toHaveTextContent("2");
    expect(within(activity).getByRole("link", { name: /lor-t-1 Wire the login form/ })).toBeInTheDocument();
    expect(within(activity).getByText("+1")).toHaveAttribute("title", "lor-t-2");
  });

  test("an idle lone initiative says 0 and none; with a table above, the card leaves it to the row", async () => {
    mockApi.initiatives.mockResolvedValue([busy]);
    const lone = renderPage();
    const activity = await screen.findByLabelText("Busy rollout activity");
    const value = (term: string) => within(activity).getByText(term).nextElementSibling;
    expect(value("Agents")).toHaveTextContent("0");
    expect(value("Active ticket")).toHaveTextContent("None");
    lone.unmount();

    mockApi.initiatives.mockResolvedValue([quiet, busy]);
    renderPage();
    await screen.findByRole("table", { name: /Initiatives/ });
    expect(screen.queryByLabelText(/activity$/)).not.toBeInTheDocument();
  });
});

describe("the card's autopilot switch", () => {
  const section = async () => within(await screen.findByRole("region", { name: "Autopilot" }));

  test("off, a picked cap is sent with Turn on, and the overview re-reads the switch", async () => {
    mockApi.initiatives.mockResolvedValue([initiative()]);
    mockApi.setTicketAutopilot.mockResolvedValue(pilot({ enabled: true, max_parallel: 5, in_flight: 1 }));
    const user = userEvent.setup();
    renderPage();

    const pilotSection = await section();
    expect(await pilotSection.findByText("Off")).toBeInTheDocument();
    expect(pilotSection.getByRole("button", { name: "Turn off" })).toBeDisabled();
    await user.selectOptions(pilotSection.getByRole("combobox", { name: "Most tickets the autopilot runs at once" }), "5");
    expect(mockApi.setTicketAutopilot).not.toHaveBeenCalled();
    const loads = mockApi.initiatives.mock.calls.length;

    await user.click(pilotSection.getByRole("button", { name: "Turn on" }));

    expect(mockApi.setTicketAutopilot).toHaveBeenCalledWith("i1", { enabled: true, max_parallel: 5 });
    expect(await pilotSection.findByText("On")).toBeInTheDocument();
    expect(pilotSection.getByText(/1 of 5 running/)).toBeInTheDocument();
    await waitFor(() => expect(mockApi.initiatives.mock.calls.length).toBeGreaterThan(loads));
  });

  test("on, Turn off stops it", async () => {
    mockApi.initiatives.mockResolvedValue([initiative({ autopilot: true })]);
    mockApi.ticketAutopilot.mockResolvedValue(pilot({ enabled: true }));
    mockApi.setTicketAutopilot.mockResolvedValue(pilot());
    const user = userEvent.setup();
    renderPage();

    const pilotSection = await section();
    await user.click(await pilotSection.findByRole("button", { name: "Turn off" }));

    expect(mockApi.setTicketAutopilot).toHaveBeenCalledWith("i1", { enabled: false });
    expect(await pilotSection.findByRole("button", { name: "Turn on" })).toBeEnabled();
  });

  test("a stopped autopilot says why", async () => {
    mockApi.initiatives.mockResolvedValue([initiative()]);
    mockApi.ticketAutopilot.mockResolvedValue(pilot({ paused_reason: "three runs failed in a row" }));
    renderPage();

    const pilotSection = await section();
    expect(await pilotSection.findByRole("alert")).toHaveTextContent("Stopped itself: three runs failed in a row");
    expect(pilotSection.getByText("Stopped itself")).toBeInTheDocument();
  });

  test("a load failure says so and retries", async () => {
    mockApi.initiatives.mockResolvedValue([initiative()]);
    mockApi.ticketAutopilot.mockRejectedValueOnce(new Error("boom")).mockResolvedValue(pilot());
    const user = userEvent.setup();
    renderPage();

    const pilotSection = await section();
    expect(await pilotSection.findByRole("alert")).toHaveTextContent("Could not load the autopilot: boom");
    await user.click(pilotSection.getByRole("button", { name: "Retry" }));
    expect(await pilotSection.findByRole("button", { name: "Turn on" })).toBeInTheDocument();
  });

  test("a failed refresh keeps the switch and says it may be stale", async () => {
    jest.useFakeTimers();
    try {
      mockApi.initiatives.mockResolvedValue([initiative()]);
      renderPage();
      const pilotSection = await section();
      expect(await pilotSection.findByRole("button", { name: "Turn on" })).toBeInTheDocument();

      mockApi.ticketAutopilot.mockRejectedValue(new Error("server went away"));
      await act(async () => {
        jest.advanceTimersByTime(30_000);
      });

      expect(await pilotSection.findByTestId("initiative-autopilot-refresh-failed")).toHaveTextContent("server went away");
      expect(pilotSection.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
    } finally {
      jest.useRealTimers();
    }
  });
});
