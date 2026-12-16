import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type { InitiativePlan, PlannerSnapshot } from "../../api/initiativeApi";
import {
  TopbarCrumbs,
  TopbarPageSlot,
  TopbarPageSlotProvider,
} from "../../components/TopbarPageSlot";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { findUsabilityProblems } from "../../lib/usabilityCheck";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useTicketRefStore } from "../../state/ticketRefStore";
import { InitiativePlanPage } from "../InitiativePlanPage";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

/**
 * The Friction tab, read over the plan page's own tablist.
 *
 * Ticket `lg-carry-product-828` · acceptance criteria 7-12 · spec `b2c65b12`
 * U1. Every test here is RED until the tab exists; the server half is in
 * `server/tests/test_friction_rollup.py` and `test_friction_evidence_api.py`.
 *
 * Two seams the implementer adds are named here rather than imported, because a
 * red test may not break the typecheck gate (the lg-run-durability-3087
 * precedent): `InitiativePlan.friction` and `initiativeApi.frictionEvidence`.
 * When they land, both aliases below are redundant and go — the assertions do
 * not change.
 */
interface FrictionLoopRow {
  loop_key: string;
  loop: string;
  role: string;
  cheapest_exit: string;
  later_exits: string[];
  evidence_count: number;
  last_seen_at: string;
}

interface FrictionGroup {
  workspace_slug: string;
  loop_count: number;
  loops: FrictionLoopRow[];
}

interface FrictionRollUp {
  groups: FrictionGroup[];
  incomplete: { loop: string; missing: string[]; ticket_external_id: string }[];
  total_loops: number;
}

interface FrictionEvidenceList {
  loop_key: string;
  loop: string;
  evidence: {
    ticket_id: string;
    ticket_external_id: string;
    ticket_title: string;
    run_id: string;
    what_was_manual: string;
    should_the_system_have_handled_it: boolean;
    disagreement: string;
    created_at: string;
  }[];
}

/** The per-loop read AC12 puts on its own endpoint. Replaced by `mockApi.frictionEvidence`. */
const frictionEvidence = jest.fn<Promise<FrictionEvidenceList>, [string, string]>();

/**
 * AC8's measured volume, scaled to what one jsdom render can hold while still
 * crossing every threshold the design decided: 4 workspace groups, a largest
 * group over the 12-row cap, and a largest loop with ~45 evidence records.
 * Measured read-only on the live database 2026-12-15 — 818 monitor_finding rows
 * collapsing to 53 titles, 806 rework_feedback rows to 18 — over the largest
 * initiative's 376-ticket subtree.
 */
const GROUPS: { slug: string; loops: number }[] = [
  { slug: "tinkercg", loops: 21 },
  { slug: "loregarden", loops: 17 },
  { slug: "loremaker", loops: 8 },
  { slug: "lore-eden", loops: 4 },
];

const ROLES = ["retry", "judge", "approve", "carry_context", "trigger_by_hand", "stand_in"];
const EXITS = [
  "delete_stale_rule",
  "change_nearest_artifact",
  "mechanical_check",
  "new_skill",
  "automatic_trigger",
  "global_rule",
  "advise_person",
];

function loopRows(slug: string, count: number): FrictionLoopRow[] {
  return Array.from({ length: count }, (_unused, n) => ({
    loop_key: `${slug}-loop-${n}-abcdef123456`,
    loop: `${slug} loop ${n}: a person stepped in again`,
    role: ROLES[n % ROLES.length],
    cheapest_exit: EXITS[n % EXITS.length],
    later_exits: EXITS.slice((n % EXITS.length) + 1),
    // Descending, so the default sort is already the server's answer.
    evidence_count: count * 2 - n,
    last_seen_at: `2026-12-${String(1 + (n % 14)).padStart(2, "0")}T00:00:00Z`,
  }));
}

function rollup(overrides: Partial<FrictionRollUp> = {}): FrictionRollUp {
  const groups = GROUPS.map((g) => ({
    workspace_slug: g.slug,
    loop_count: g.loops,
    loops: loopRows(g.slug, g.loops),
  }));
  // The largest loop of the largest group carries the measured maximum.
  groups[0].loops[0].evidence_count = 45;
  return {
    groups,
    incomplete: [
      { loop: "nobody named the number", missing: ["improvement_metric"], ticket_external_id: "lg-carry-product-900" },
      { loop: "nobody named either", missing: ["improvement_metric", "outside_judge"], ticket_external_id: "lg-carry-product-901" },
    ],
    total_loops: GROUPS.reduce((sum, g) => sum + g.loops, 0),
    ...overrides,
  };
}

function evidenceList(loopKey: string, loop: string, count: number): FrictionEvidenceList {
  return {
    loop_key: loopKey,
    loop,
    evidence: Array.from({ length: count }, (_unused, n) => ({
      ticket_id: `uuid-${n}`,
      ticket_external_id: `lg-carry-product-${800 + n}`,
      ticket_title: `A ticket a run was on (${n})`,
      run_id: `run_${n}`,
      what_was_manual: `re-ran the gate by hand (${n})`,
      should_the_system_have_handled_it: true,
      disagreement: n === 1 ? "role: stand_in; proposed_exit: new_skill" : "",
      created_at: `2026-12-${String(1 + (n % 14)).padStart(2, "0")}T0${n % 10}:00:00Z`,
    })),
  };
}

/** The plan the page already renders, with the roll-up attached (AC2's seam). */
function plan(friction: FrictionRollUp | undefined = rollup()): InitiativePlan {
  const base = {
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
    milestones: [
      {
        id: "m0",
        external_id: "lg-friction-ms-1",
        title: "Friction as data",
        state: "backlog",
        workspace_slug: "loregarden",
        work_item_type: "milestone",
        member: false,
        plan_order: 0,
        target_date: null,
        forecast_date: "2026-12-25",
        planned_date: null,
        drift_days: null,
        status: "unscheduled",
        basis: "agent_time",
        remaining: 1,
        total: 1,
        counts: { ready: 1 },
        assumed: 0,
      },
    ],
    paces: [{ workspace_slug: "loregarden", per_day: 2.33, completed: 49, basis: "workspace_throughput" }],
    window_days: 21,
    pending_proposal: null,
    nodes: [
      {
        id: "t0",
        external_id: "lg-carry-product-828",
        title: "Friction as data",
        workspace_slug: "loregarden",
        state: "in_progress",
        status: "running",
        lane: "lane-0",
        milestone_id: "m0",
        step: 1,
        deps: [],
        waiting_on: [],
        start: null,
        finish: "2026-12-20T00:00:00Z",
        duration_days: 1,
        basis: "agent_time",
        assumed: false,
        critical: false,
        external: false,
      },
    ],
    critical_path: [],
    cyclic: [],
    lanes: ["lane-0"],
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
    generated_at: "2026-12-15T12:00:00Z",
    friction,
    // `InitiativePlan.outcome` is REQUIRED on the landed contract
    // (api/initiativeApi.ts), so no transport returns friction without it and
    // a fixture omitting it is a payload the server cannot send. The cast
    // below is why TypeScript never said so. Empty here: this suite is about
    // the Friction tab, and the Outcome tab's own suite covers its contents.
    outcome: {
      groups: [],
      total_results: 0,
      uncovered_by_any_criterion: 0,
      window_days: 21,
      current: { friction_records: 0, wrong_results: 0, uncovered_by_any_criterion: 0, abandoned: 0 },
      previous: { friction_records: 0, wrong_results: 0, uncovered_by_any_criterion: 0, abandoned: 0 },
      reading: "not_enough_data",
    },
  };
  return base as unknown as InitiativePlan;
}

const emptyChat: PlannerSnapshot = {
  initiative_id: "init1",
  messages: [],
  active_turn_id: null,
  runtime: DEFAULT_RUNTIME,
  workspace_slug: "loregarden",
};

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

async function openFriction() {
  const user = userEvent.setup();
  renderPage();
  await user.click(await screen.findByRole("tab", { name: "Friction" }));
  return user;
}

/** The largest group's first row: the one over the 12-row cap and at 45 records. */
const BIGGEST = `${GROUPS[0].slug} loop 0: a person stepped in again`;

beforeEach(() => {
  jest.clearAllMocks();
  useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: {} });
  window.matchMedia = jest.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
  }));
  (api as unknown as Record<string, unknown>).frictionEvidence = frictionEvidence;
  frictionEvidence.mockResolvedValue(evidenceList(rollup().groups[0].loops[0].loop_key, BIGGEST, 45));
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
  mockApi.tickets.mockResolvedValue([]);
  mockApi.chatTurnThinking.mockResolvedValue({ turn_id: "t", content: "", answer: "", activity: "", seq: 0 });
});

// ======================================================================== //
// AC9 — where it lives, and its authority
// ======================================================================== //

test("Friction is a tab in the plan page's own tablist, with its own tabpanel", async () => {
  // AC9. Not another panel stacked on Schedule, which already carries the
  // proposal, the schedule table, the ticket search and the notes. A build that
  // appends it to the Schedule panel passes every content assertion below and
  // makes the busiest tab on the page busier.
  //
  // lg-carry-product-896 added Outcome beside it, so the list is five rather
  // than four. The assertion is still the full list in order rather than a
  // `toContain`: Friction's POSITION — after Board, before Outcome, the
  // effort count next to the outcome count it must be read with — is the part
  // of this that a later change could silently take away.
  const user = await openFriction();

  const tablist = screen.getByRole("tablist");
  expect(within(tablist).getAllByRole("tab").map((t) => t.textContent)).toEqual([
    "Schedule",
    "Gantt",
    "Board",
    "Friction",
    "Outcome",
  ]);
  const panel = screen.getByRole("tabpanel");
  expect(within(panel).getByRole("table", { name: /tinkercg/i })).toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "Milestones in phase order" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: "Schedule" }));
  expect(screen.queryByRole("table", { name: /tinkercg/i })).not.toBeInTheDocument();
});

test("the Friction tab is reached by Tab and selected by Enter or Space, like its four siblings", async () => {
  // AC11. Tab still reaches every tab and Enter/Space still selects: the
  // arrow keys were added BESIDE that, never in place of it, so this tab is no
  // more and no less reachable than Schedule, Gantt, Board and Outcome.
  //
  // This test used to end by asserting ArrowRight moved nothing, on the
  // reasoning that "a tab that answers ArrowRight when Schedule, Gantt and
  // Board do not is the inconsistency the criterion rules out". That concern
  // was right and is now met the other way round: lg-carry-product-896's
  // AC11 requires the Outcome tab to be reached with the arrow keys, so the
  // handler went on the shared tablist and ALL FIVE tabs answer both arrows.
  // The inconsistency the old assertion guarded against cannot arise.
  const user = userEvent.setup();
  renderPage();
  const tab = await screen.findByRole("tab", { name: "Friction" });

  tab.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("tabpanel")).toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: "Schedule" }));
  screen.getByRole("tab", { name: "Friction" }).focus();
  await user.keyboard(" ");
  expect(within(screen.getByRole("tabpanel")).getByRole("table", { name: /tinkercg/i })).toBeInTheDocument();

  // Both arrows move selection AND focus, consistently for every tab.
  screen.getByRole("tab", { name: "Friction" }).focus();
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tab", { name: "Outcome" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Outcome" })).toHaveFocus();

  await user.keyboard("{ArrowLeft}");
  expect(screen.getByRole("tab", { name: "Friction" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Friction" })).toHaveFocus();

  // Tab remains a tab stop on every tab: the arrows are an addition.
  expect(screen.getByRole("tab", { name: "Schedule" })).not.toHaveAttribute("tabindex", "-1");
  expect(screen.getByRole("tab", { name: "Outcome" })).not.toHaveAttribute("tabindex", "-1");
});

test("each group is a real table of the measured columns, in order, headed by its workspace and loop count", async () => {
  // AC9. The row idiom is ScheduleTable's, unchanged: a real <table>, column
  // headers with an explicit scope, counts right-aligned in tabular-nums.
  // Columns in the stated order, because "Evidence" being somewhere on the row
  // is not the same as the operator finding it where the design put it.
  await openFriction();

  const group = screen.getByRole("table", { name: /tinkercg/i });
  expect(within(group).getAllByRole("columnheader").map((h) => h.textContent?.trim())).toEqual([
    "Loop",
    "Role",
    "Cheapest exit",
    "Evidence",
    "Last seen",
  ]);
  for (const header of within(group).getAllByRole("columnheader")) {
    expect(header).toHaveAttribute("scope", "col");
  }
  expect(screen.getAllByRole("table").map((t) => t.getAttribute("aria-label") ?? "")).toEqual(
    GROUPS.map((g) => expect.stringContaining(g.slug)),
  );
  expect(findUsabilityProblems(document.body)).toEqual([]);
});

test("groups are ordered by loop count descending, and a workspace owning no loops is not rendered", async () => {
  // AC8. The order is the server's (F7.1); the panel renders what it is handed
  // and invents no heading. `lore-eden` owning nothing here means no heading at
  // all, not a heading with a nought beside it.
  mockApi.initiativePlan.mockResolvedValue(
    plan(rollup({ groups: rollup().groups.filter((g) => g.workspace_slug !== "lore-eden") })),
  );
  await openFriction();

  expect(screen.getAllByRole("table").map((t) => t.getAttribute("aria-label"))).toEqual([
    expect.stringContaining("tinkercg"),
    expect.stringContaining("loregarden"),
    expect.stringContaining("loremaker"),
  ]);
  expect(screen.queryByText(/lore-eden/)).not.toBeInTheDocument();
});

test("a group past twelve rows shows twelve and names how many more", async () => {
  // AC8. 21 loops in the largest group, 12 rendered, the rest on request. The
  // off-by-one that survives a "renders fewer than all" assertion is eleven or
  // thirteen, so the count is asserted exactly.
  const user = await openFriction();

  const group = screen.getByRole("table", { name: /tinkercg/i });
  expect(within(group).getAllByRole("rowheader")).toHaveLength(12);

  await user.click(screen.getByRole("button", { name: "Show all 21 loops in tinkercg" }));
  expect(within(screen.getByRole("table", { name: /tinkercg/i })).getAllByRole("rowheader")).toHaveLength(21);
});

test("loops are sorted by Evidence descending by default, and the sort control says so", async () => {
  // AC8 / AC9. `aria-sort` on the header is how a screen reader is told which
  // column the order comes from; a visual caret alone says it to nobody else.
  await openFriction();

  const group = screen.getByRole("table", { name: /tinkercg/i });
  const evidence = within(group).getByRole("columnheader", { name: /Evidence/ });
  expect(evidence).toHaveAttribute("aria-sort", "descending");

  const counts = within(group)
    .getAllByRole("row")
    .slice(1)
    .map((row) => Number(within(row).getAllByRole("cell").at(-2)?.textContent));
  expect(counts).toEqual([...counts].sort((a, b) => b - a));
});

// ======================================================================== //
// AC8 — the filter, at every volume
// ======================================================================== //

test("the filter is present above the groups at every volume and announces how much it narrowed", async () => {
  // AC8. Present even below 50 rows, because the measured loop count straddles
  // that threshold and a filter appearing and disappearing between 30-second
  // polls is worse than one always there. A build that renders it only past
  // `LONG_LIST` passes the big-fixture case and flickers on the real one.
  const user = await openFriction();

  const filter = screen.getByRole("textbox", { name: /filter/i });
  expect(screen.getByText("50 of 50 loops")).toBeInTheDocument();

  await user.type(filter, "tinkercg loop 1");
  await waitFor(() => expect(screen.getByText(/of 50 loops/)).toBeInTheDocument());
  expect(screen.queryByRole("table", { name: /loremaker/i })).not.toBeInTheDocument();
});

test("the filter narrows by role and by exit, not only by name", async () => {
  // AC8 names three: name, role and exit. A substring match over the loop name
  // alone passes the test above and answers neither of the other two, which are
  // the two an operator asking "which of these is a judge loop" types.
  const user = await openFriction();
  const filter = screen.getByRole("textbox", { name: /filter/i });

  await user.type(filter, "carry_context");
  await waitFor(() => expect(screen.getByText(/of 50 loops/)).toBeInTheDocument());
  expect(screen.getAllByRole("rowheader").length).toBeGreaterThan(0);

  await user.clear(filter);
  await user.type(filter, "mechanical_check");
  await waitFor(() => expect(screen.getAllByRole("rowheader").length).toBeGreaterThan(0));
});

test("a small initiative still gets the filter", async () => {
  // AC8's "at EVERY volume", stated as its own case so the threshold cannot
  // creep back in as a `loops.length > n` guard.
  mockApi.initiativePlan.mockResolvedValue(
    plan(rollup({ groups: [{ workspace_slug: "loregarden", loop_count: 2, loops: loopRows("loregarden", 2) }], total_loops: 2 })),
  );
  await openFriction();

  expect(screen.getByRole("textbox", { name: /filter/i })).toBeInTheDocument();
  expect(screen.getByText("2 of 2 loops")).toBeInTheDocument();
});

// ======================================================================== //
// AC9 / AC11 / AC12 — the disclosure and its evidence
// ======================================================================== //

test("a loop's name is its only control, and opens that loop's evidence records", async () => {
  // AC9. One primary action per row, with no second competing control: a row
  // carrying both a disclosure and an "open the ticket" link makes the operator
  // choose before they know what either does.
  const user = await openFriction();

  const row = screen.getAllByRole("rowheader")[0];
  const controls = within(row).getAllByRole("button");
  expect(controls).toHaveLength(1);
  const toggle = controls[0];
  expect(toggle).toHaveAttribute("aria-expanded", "false");

  await user.click(toggle);

  await waitFor(() => expect(toggle).toHaveAttribute("aria-expanded", "true"));
  expect(frictionEvidence).toHaveBeenCalledWith("init1", rollup().groups[0].loops[0].loop_key);
  const evidence = await screen.findByRole("link", { name: /lg-carry-product-800/ });
  expect(evidence).toHaveAttribute("href", expect.stringContaining("lg-carry-product-800"));
});

test("Escape collapses the focused loop and leaves focus on its own toggle", async () => {
  // AC11. No focus trap, because nothing here opens a modal — so Escape has one
  // job, and losing focus to the document body after it is the bug.
  const user = await openFriction();
  const toggle = within(screen.getAllByRole("rowheader")[0]).getByRole("button");

  await user.click(toggle);
  await waitFor(() => expect(toggle).toHaveAttribute("aria-expanded", "true"));
  await user.keyboard("{Escape}");

  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(toggle).toHaveFocus();
});

test("while a loop's evidence is in flight the toggle keeps its label, is busy, and refuses a second request", async () => {
  // AC11. Two separate mutants: a toggle relabelled "Loading…" loses the name a
  // screen reader just read, and a second activation that fires a second
  // request doubles the read the criterion exists to keep small. Every other
  // row, the filter and the sort controls stay live throughout.
  let resolveEvidence: (value: FrictionEvidenceList) => void = () => {};
  frictionEvidence.mockReturnValue(
    new Promise<FrictionEvidenceList>((resolve) => {
      resolveEvidence = resolve;
    }),
  );
  const user = await openFriction();
  const toggle = within(screen.getAllByRole("rowheader")[0]).getByRole("button");
  const label = toggle.textContent;

  await user.click(toggle);

  await waitFor(() => expect(toggle).toHaveAttribute("aria-busy", "true"));
  expect(toggle.textContent).toBe(label);
  await user.click(toggle);
  expect(frictionEvidence).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("textbox", { name: /filter/i })).toBeEnabled();
  expect(within(screen.getAllByRole("rowheader")[1]).getByRole("button")).toBeEnabled();

  await act(async () => {
    resolveEvidence(evidenceList(rollup().groups[0].loops[0].loop_key, BIGGEST, 2));
    await Promise.resolve();
  });
  await waitFor(() => expect(toggle).not.toHaveAttribute("aria-busy", "true"));
});

test("a slow evidence read shows skeleton rows a screen reader can name", async () => {
  // AC10. Three skeleton rows beneath the loop, labelled "Loading this loop's
  // evidence" — the shimmer is the surface's only motion (AC11), and a
  // skeleton with no accessible name is a silent pause.
  frictionEvidence.mockReturnValue(new Promise<FrictionEvidenceList>(() => {}));
  await openFriction();
  const toggle = within(screen.getAllByRole("rowheader")[0]).getByRole("button");

  await userEvent.click(toggle);

  expect(await screen.findByLabelText("Loading this loop's evidence")).toBeInTheDocument();
});

test("a failed evidence read stays on the row, keeps the counts' authority, and retries that one loop", async () => {
  // AC10. Inline, not a toast and not the page's pane: the failure is one
  // loop's, and the counts above it are still the plan's own. Not dismissible,
  // because dismissing it reads as "all clear" over counts the operator is
  // about to decide against.
  frictionEvidence.mockRejectedValueOnce(new ApiError(503, "the database is locked"));
  const user = await openFriction();
  const toggle = within(screen.getAllByRole("rowheader")[0]).getByRole("button");

  await user.click(toggle);

  const notice = await screen.findByRole("alert");
  expect(notice).toHaveTextContent("This loop's evidence could not be loaded: the database is locked.");
  expect(notice).toHaveTextContent("The counts above are still accurate.");
  expect(within(notice).queryByRole("button", { name: /dismiss|close/i })).not.toBeInTheDocument();

  frictionEvidence.mockResolvedValueOnce(evidenceList(rollup().groups[0].loops[0].loop_key, BIGGEST, 1));
  await user.click(within(notice).getByRole("button", { name: "Retry" }));

  await waitFor(() => expect(frictionEvidence).toHaveBeenCalledTimes(2));
  expect(await screen.findByRole("link", { name: /lg-carry-product-800/ })).toBeInTheDocument();
});

test("an expanded loop's disagreement is shown on its evidence row and nowhere above it", async () => {
  // Out of scope, asserted: a later filing's disagreement is not incompleteness,
  // never moves a loop out of the roll-up, and the line above the groups is
  // reserved for records that are not actionable. A build that surfaces it as a
  // badge on the loop row makes those two states read as one.
  const user = await openFriction();

  await user.click(within(screen.getAllByRole("rowheader")[0]).getByRole("button"));
  await screen.findByRole("link", { name: /lg-carry-product-800/ });

  expect(screen.getByText(/role: stand_in/)).toBeInTheDocument();
  const row = screen.getAllByRole("rowheader")[0];
  expect(within(row).queryByText(/stand_in/)).not.toBeInTheDocument();
});

// ======================================================================== //
// AC12 — the incomplete records
// ======================================================================== //

test("records that are not actionable are one line above the groups, naming what each is missing", async () => {
  // AC5 / AC12. They are NEVER loop rows: a build that renders them in the
  // table makes a record nobody can act on look like a loop with a count of
  // nought, and the operator cannot tell which of the two answers is missing.
  const user = await openFriction();

  const line = screen.getByText("2 records are not actionable yet");
  expect(screen.queryByText("nobody named the number")).not.toBeInTheDocument();

  await user.click(line.closest("button") ?? line);

  const missing = await screen.findByRole("link", { name: /lg-carry-product-900/ });
  expect(missing).toHaveAttribute("href", expect.stringContaining("lg-carry-product-900"));
  expect(screen.getByText(/improvement_metric/)).toBeInTheDocument();
  expect(screen.getAllByRole("rowheader").every((r) => !r.textContent?.includes("nobody named"))).toBe(true);
});

// ======================================================================== //
// AC10 — empty, and the page's own error
// ======================================================================== //

test("with nothing filed the tab says how a record gets here, and renders no filter", async () => {
  // AC10. The empty state must not look like the error state: it names the act
  // that fills it, every control above the tabs stays live, and there is
  // nothing to filter so there is no filter box.
  mockApi.initiativePlan.mockResolvedValue(
    plan({ groups: [], incomplete: [], total_loops: 0 }),
  );
  await openFriction();

  expect(
    screen.getByText(
      "No friction has been filed under this initiative yet. An agent files one during any run " +
        "without creating a ticket; records appear here grouped by the workspace that owns the fix.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: /filter/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Schedule" })).toBeEnabled();
});

test("a failed plan read is the page's own pane, not a second one inside the tab", async () => {
  // AC10. The tab renders from the plan payload already on screen and has no
  // load of its own, so the plan's failure is the plan page's to report — one
  // Retry that re-requests the plan, not two notices saying the same thing.
  mockApi.initiativePlan.mockRejectedValue(new ApiError(500, "the plan could not be built"));
  const user = userEvent.setup();
  renderPage();

  const notice = await screen.findByRole("alert");
  expect(notice).toHaveTextContent("The plan could not be loaded: the plan could not be built");
  expect(screen.queryByRole("tab", { name: "Friction" })).not.toBeInTheDocument();

  mockApi.initiativePlan.mockResolvedValue(plan());
  await user.click(within(notice).getByRole("button", { name: "Retry" }));

  expect(await screen.findByRole("tab", { name: "Friction" })).toBeInTheDocument();
});

// ======================================================================== //
// AC9 — the one signature move
// ======================================================================== //

test("each loop row carries one ranked exit chip, with the later exits muted behind it", async () => {
  // AC9. Exactly one signature move, and the restraint is the other half of it:
  // the chip names the CHEAPEST exit that could still close the loop, and the
  // later ones are present and muted rather than absent or equally loud.
  await openFriction();

  const row = screen.getAllByRole("row")[1];
  const cell = within(row).getAllByRole("cell")[1];
  const chips = within(cell).getAllByText(/[a-z_]+/);

  expect(chips[0]).toHaveTextContent(rollup().groups[0].loops[0].cheapest_exit);
  const later = rollup().groups[0].loops[0].later_exits;
  expect(within(cell).getByText(later[0], { exact: false })).toBeInTheDocument();
  expect(within(cell).getByText(later[0], { exact: false }).className).toMatch(/muted/);
});
