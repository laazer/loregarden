import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../api/client";
import type { TicketState, TicketTreeNode } from "../../api/types";
import type { ActiveRun } from "../../lib/queueSocket";
import { findUsabilityProblems } from "../../lib/usabilityCheck";
import { useQueueStatus, type QueueStatusValue } from "../../state/QueueStatusContext";
import { pushToast } from "../../state/toastStore";
import { useUiStore } from "../../state/uiStore";
import type { Approval } from "../../api/chatTypes";
import { WorkItemsPage } from "../WorkItemsPage";

jest.mock("../../api/client");
const mockApi = api as jest.Mocked<typeof api> & { doneTicketShip: jest.Mock };

jest.mock("../../state/toastStore", () => ({
  ...jest.requireActual("../../state/toastStore"),
  pushToast: jest.fn(),
}));
const mockToast = pushToast as jest.MockedFunction<typeof pushToast>;

jest.mock("../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));
const mockQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;

function running(...runs: Partial<ActiveRun>[]) {
  mockQueueStatus.mockReturnValue({
    activeRuns: runs.map(
      (r, i) =>
        ({
          run_id: `run-${i}`,
          slot_number: i + 1,
          elapsed_seconds: 125,
          status: "running",
          agent_id: "implementer",
          ...r,
        }) as ActiveRun,
    ),
    error: null,
    loading: false,
  } as QueueStatusValue);
}

function node(id: string, overrides: Partial<TicketTreeNode> = {}): TicketTreeNode {
  return {
    id,
    external_id: `lg-${id}`,
    title: `Ticket ${id}`,
    state: "backlog",
    priority: 2,
    work_item_type: "feature",
    workspace_slug: "loregarden",
    workflow_stage_name: "",
    workflow_stage_status: "pending",
    child_count: 0,
    children: [],
    ...overrides,
  };
}

/**
 * The live database's shape on 2026-10-19 (read-only): 1,665 tickets under 78
 * roots; 1,121 backlog, 70 in progress, 15 blocked, 446 done, 13 won't do; 15
 * stages awaiting a person. Deterministic, so a count asserted here is exact.
 */
function prodShapedTree(): TicketTreeNode[] {
  const states: [TicketState, number][] = [
    ["backlog", 1121],
    ["in_progress", 70],
    ["blocked", 15],
    ["done", 446],
    ["wont_do", 13],
  ];
  const workspaces = ["loregarden", "blobert", "lore-eden", "tinkercg", "loremaker"];
  // Live titles are all distinct; numbered copies of one sentence would be
  // a wall of repeated text the real page never draws.
  const verbs = ["Fix", "Add", "Split", "Cache", "Retry", "Surface", "Gate", "Index", "Stream", "Reap", "Migrate"];
  const things = ["the run ledger", "queue estimates", "memory search", "the hook installer", "branch triage", "stage reports", "approval routing", "the capacity ledger", "worktree cleanup", "CI status", "ticket import", "agent handoffs", "the diff view"];
  const why = ["under load", "for blocked runs", "across workspaces", "on restart", "when the gate throws", "for long titles", "at phone width", "after a squash merge", "before the push", "without a terminal", "in the sandbox", "for member tickets", "on a stale checkout"];
  const leaves: TicketTreeNode[] = [];
  let i = 0;
  let awaiting = 0;
  for (const [state, count] of states) {
    for (let k = 0; k < count - (state === "backlog" ? 78 : 0); k += 1, i += 1) {
      const isAwaiting = state === "in_progress" && awaiting < 15;
      if (isAwaiting) awaiting += 1;
      leaves.push(
        node(`t${i}`, {
          title: `${verbs[i % verbs.length]} ${things[i % things.length]} ${why[Math.floor(i / 143) % why.length]}`,
          state,
          priority: (i % 3) + 1,
          workspace_slug: workspaces[i % workspaces.length],
          workflow_stage_name: state === "in_progress" ? "Implement" : "",
          workflow_stage_status: isAwaiting ? "awaiting" : state === "in_progress" ? "running" : "pending",
        }),
      );
    }
  }
  return Array.from({ length: 78 }, (_, r) => {
    const children = leaves.filter((_, idx) => idx % 78 === r);
    return node(`m${r}`, {
      title: `Milestone ${r}`,
      work_item_type: "milestone",
      children,
      child_count: children.length,
    });
  });
}

function renderPage(path = "/work-items") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={client}>
        <WorkItemsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

function bodyRows() {
  return within(screen.getByRole("table")).getAllByRole("row").slice(1);
}

describe("WorkItemsPage", () => {
  const emptyShips = {
    probes: [
      {
        workspace_id: "ws",
        workspace_slug: "loregarden",
        probed_at: "2026-10-28T00:00:00Z",
        listing_state: "complete" as const,
        error: null,
        violations: [],
      },
    ],
  };

  beforeEach(() => {
    mockApi.ticketTree.mockReset();
    mockApi.approvals.mockReset().mockResolvedValue([]);
    mockApi.doneTicketShip = jest.fn().mockResolvedValue(emptyShips);
    mockToast.mockClear();
    running();
  });

  it("opens on the tickets that need the operator, each with its reason", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage();

    await screen.findByRole("table");
    expect(screen.getByRole("button", { name: /Needs me/ })).toHaveAttribute("aria-pressed", "true");
    expect(bodyRows()).toHaveLength(15);
    expect(screen.getByRole("columnheader", { name: "Why it needs you" })).toBeInTheDocument();
    expect(within(bodyRows()[0]).getByText("Your approval or answer")).toBeInTheDocument();
  });

  it("links each title to the ticket in the Console", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage();

    const link = within((await screen.findAllByRole("row"))[1]).getAllByRole("link")[0];
    expect(link.getAttribute("href")).toMatch(/^\/tickets\/t\d+\/timeline$/);
  });

  it("draws a page of open tickets at a time, not all 1,206", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage("/work-items?view=open");

    await screen.findByRole("table");
    expect(bodyRows()).toHaveLength(200);
    fireEvent.click(screen.getByRole("button", { name: /Show 200 more of 1006 remaining/ }));
    expect(bodyRows()).toHaveLength(400);
  });

  it("starts again at one page when the sort changes", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage("/work-items?view=open");
    await screen.findByRole("table");

    fireEvent.click(screen.getByRole("button", { name: /Show 200 more/ }));
    fireEvent.click(within(screen.getByRole("columnheader", { name: /Title/ })).getByRole("button"));
    expect(bodyRows()).toHaveLength(200);
  });

  it("is usable at production volume", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    const { container } = renderPage("/work-items?view=open");

    await screen.findByRole("table");
    expect(findUsabilityProblems(container)).toEqual([]);
  });

  it("sorts by a column and says so to assistive tech", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage("/work-items?view=open");
    await screen.findByRole("table");

    const header = screen.getByRole("columnheader", { name: /Workspace/ });
    fireEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "ascending");
    expect(within(bodyRows()[0]).getByText("blobert")).toBeInTheDocument();
  });

  it("narrows by search and offers a way back when nothing matches", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage("/work-items?view=all");
    await screen.findByRole("table");

    fireEvent.change(screen.getByRole("searchbox", { name: "Search work items" }), {
      target: { value: "no such ticket" },
    });
    expect(screen.getByText("No work items match these filters.")).toBeInTheDocument();
    fireEvent.click(within(screen.getByText("No work items match these filters.").parentElement!).getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("shows what is running, as the Console does, and lists those tickets in the Running view", async () => {
    mockApi.ticketTree.mockResolvedValue([
      node("a", { state: "in_progress", title: "Alpha" }),
      node("b", { state: "in_progress", title: "Beta" }),
      node("c", { title: "Gamma" }),
    ]);
    running(
      { ticket_id: "a", ticket_title: "Alpha", ticket_code: "lg-a" },
      { ticket_id: "b", ticket_title: "Beta", ticket_code: "lg-b", status: "succeeded" },
    );
    renderPage("/work-items?view=running");

    const strip = await screen.findByRole("region", { name: "Tickets running now" });
    expect(within(strip).getAllByRole("button")).toHaveLength(2);
    expect(screen.getByRole("button", { name: /Running/ })).toHaveAttribute("aria-pressed", "true");
    await screen.findByRole("table");
    expect(bodyRows()).toHaveLength(2);
    expect(within(bodyRows()[0]).getByText("running 2m 5s")).toBeInTheDocument();
  });

  it("says plainly when nothing is running", async () => {
    mockApi.ticketTree.mockResolvedValue([node("a")]);
    renderPage("/work-items?view=running");

    expect(await screen.findByText(/Nothing is running/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Tickets running now" })).toBeNull();
  });

  it("narrows by a filter menu, reads filters from the URL, and clears them", async () => {
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    renderPage("/work-items?view=all&prio=1&ws=blobert");
    await screen.findByRole("table");

    // 1,665 tickets; priority 1 is every third leaf, blobert every fifth.
    const count = () => Number(screen.getByText(/\d+ tickets?$/).textContent!.split(" ")[0]);
    const narrowed = count();
    expect(narrowed).toBeGreaterThan(0);
    expect(bodyRows().every((row) => within(row).queryByRole("img", { name: "Priority P1 — High" }) !== null)).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /Type/ }));
    fireEvent.click(screen.getByRole("option", { name: /Milestones/ }));
    expect(screen.getByText("No work items match these filters.")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: /Clear filters/ })[0]);
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(count()).toBe(1665);
  });

  it("says nothing needs the operator, distinctly from an error, and points at open work", async () => {
    mockApi.ticketTree.mockResolvedValue([node("a"), node("b", { state: "done" })]);
    renderPage();

    expect(
      await screen.findByText(
        "Nothing needs you right now. A ticket lands here when a stage waits for your approval or answer, is blocked on something only a person can do, or is done while its ship is not green.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show open tickets (1)" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("lists a 1624-shaped done ticket with a GitHub Why link, and not a plain done ticket", async () => {
    mockApi.ticketTree.mockResolvedValue([
      node("await", { state: "in_progress", workflow_stage_status: "awaiting", title: "Needs a gate" }),
      node("1624", {
        id: "t-1624",
        external_id: "lg-living-map-1624",
        state: "done",
        title: "Map the hive",
      }),
      node("plain", { state: "done", title: "Already shipped" }),
    ]);
    mockApi.doneTicketShip.mockResolvedValue({
      probes: [
        {
          ...emptyShips.probes[0],
          violations: [
            {
              ticket_id: "t-1624",
              external_id: "lg-living-map-1624",
              title: "Map the hive",
              reason: "failing",
              pr_number: 733,
              pr_url: "https://github.com/o/r/pull/733",
              check_names: ["Server (Python)", "Client (TypeScript)"],
              carrying_branch: "integration/lg-living-map-1618",
              ci_run_result: null,
            },
          ],
        },
      ],
    });
    renderPage();

    await screen.findByRole("table");
    expect(screen.getByRole("button", { name: /Needs me/ })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("Map the hive")).toBeInTheDocument();
    const why = screen.getByRole("link", { name: "PR #733 failing" });
    expect(why).toHaveAttribute("href", "https://github.com/o/r/pull/733");
    expect(why).toHaveAttribute("target", "_blank");
    expect(why).toHaveAttribute("rel", "noreferrer");
    expect(screen.queryByRole("button", { name: "PR #733 failing" })).toBeNull();
    expect(screen.queryByText("Already shipped")).not.toBeInTheDocument();
    expect(screen.getByText("Needs a gate")).toBeInTheDocument();
  });

  it("shows Never reached remote as text, not a control", async () => {
    mockApi.ticketTree.mockResolvedValue([
      node("nrr", { id: "t-nrr", state: "done", title: "Unpushed work" }),
    ]);
    mockApi.doneTicketShip.mockResolvedValue({
      probes: [
        {
          ...emptyShips.probes[0],
          violations: [
            {
              ticket_id: "t-nrr",
              external_id: "lg-nrr",
              title: "Unpushed work",
              reason: "never_reached_remote",
              pr_number: null,
              pr_url: null,
              check_names: [],
              carrying_branch: "loregarden/lg-nrr",
              ci_run_result: null,
            },
          ],
        },
      ],
    });
    renderPage();

    await screen.findByRole("table");
    expect(screen.getByText("Never reached remote")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Never reached remote/ })).toBeNull();
  });

  it("toasts when ships did not load and keeps awaiting rows", async () => {
    mockApi.ticketTree.mockResolvedValue([
      node("await", { state: "in_progress", workflow_stage_status: "awaiting", title: "Needs a gate" }),
    ]);
    mockApi.doneTicketShip.mockRejectedValue(new Error("gh down"));
    renderPage();

    await screen.findByRole("table");
    expect(screen.getByText("Needs a gate")).toBeInTheDocument();
    await waitFor(() =>
      expect(mockToast).toHaveBeenCalledWith(
        expect.objectContaining({
          tone: "error",
          title: "Ships did not load",
          message: expect.stringMatching(/gh down/),
        }),
      ),
    );
  });

  it("notes an incomplete ship list in the count line without emptying the table", async () => {
    mockApi.ticketTree.mockResolvedValue([
      node("await", { state: "in_progress", workflow_stage_status: "awaiting", title: "Needs a gate" }),
    ]);
    mockApi.doneTicketShip.mockResolvedValue({
      probes: [{ ...emptyShips.probes[0], listing_state: "incomplete" }],
    });
    renderPage();

    await screen.findByRole("table");
    expect(screen.getByText("Needs a gate")).toBeInTheDocument();
    expect(screen.getByText(/ships incomplete/)).toBeInTheDocument();
  });

  it("reports a failed load with a retry", async () => {
    mockApi.ticketTree.mockRejectedValueOnce(new Error("server unavailable"));
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("server unavailable");
    mockApi.ticketTree.mockResolvedValue([node("a", { workflow_stage_status: "awaiting" })]);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("table")).toBeInTheDocument();
  });

  it("control: the same rows as a list of five-field items are flagged", () => {
    const { container } = render(
      <ul>
        {Array.from({ length: 12 }, (_, i) => (
          <li key={i}>
            <span>lg-{i}</span>
            <span>Title {i}</span>
            <span>Backlog</span>
            <span>Implement · pending</span>
            <span>loregarden</span>
          </li>
        ))}
      </ul>,
    );
    expect(findUsabilityProblems(container).map((p) => p.kind)).toContain("tabular-list");
  });

  it("names what an awaiting ticket is asked, and opens that approval in the inbox", async () => {
    // The first fifteen in-progress leaves await a person: t1043 to t1057.
    const approval = (ticket: string, title: string): Approval =>
      ({ id: `a-${ticket}`, title, kind: "workflow_gate", ticket_id: ticket, status: "pending" }) as Approval;
    mockApi.approvals.mockResolvedValue([
      approval("t1043", "Resolve Playtest exit actions"),
      approval("t1044", "Merge conflict: integration cannot take main"),
    ]);
    mockApi.ticketTree.mockResolvedValue(prodShapedTree());
    useUiStore.setState({ inboxOpen: false });
    renderPage();

    const named = await screen.findByRole("button", { name: "Resolve Playtest exit actions" });
    expect(screen.getByRole("button", { name: "Merge conflict: integration cannot take main" })).toBeInTheDocument();
    // An awaiting ticket with no pending approval still says it waits on you.
    expect(screen.getAllByText("Your approval or answer")).toHaveLength(13);

    fireEvent.click(named);
    expect(useUiStore.getState().inboxOpen).toBe(true);
  });
});
