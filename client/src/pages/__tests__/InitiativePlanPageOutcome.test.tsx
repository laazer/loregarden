import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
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
import { planQueryKey } from "../../hooks/useInitiativePlanner";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useTicketRefStore } from "../../state/ticketRefStore";
import { InitiativePlanPage } from "../InitiativePlanPage";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

/**
 * The Outcome tab's three states that are the PAGE's, not the panel's.
 *
 * Ticket `lg-carry-product-896` · spec `9ccf9540` R10 (acceptance criterion 11).
 * `InitiativeOutcome.test.tsx` renders the panel with a payload in hand and
 * covers EMPTY and KEYBOARD. The other three states AC11 decides are not the
 * panel's to show at all — they are decided by the page around it, which is the
 * whole point of them:
 *
 *  - LOADING is the plan's existing first-load pane, and the tab is NOT
 *    rendered until the payload arrives. "The panel adds no skeleton" cannot be
 *    asserted by rendering the panel; it has to be asserted where the skeleton
 *    would go.
 *  - ERROR is the plan's own `StaleReadNotice`, and it is the ONLY failure
 *    report. A panel that cannot see the read also cannot add a second notice,
 *    so the thing to assert is that nothing else appeared and the rows stayed
 *    usable.
 *  - IN FLIGHT is the 30-second poll. There is no action to take on this
 *    surface, so a refetch must change no text and show no spinner.
 *
 * **This file exists because the break pass found all three untested.** Each is
 * a state an implementation can get wrong while every panel test stays green:
 * a skeleton added inside the panel, a second error notice beside the plan's,
 * or an `isFetching` spinner. None is reachable from a props-only render.
 */

/** AC10's window: the same `window_days` the plan page already prints for pace. */
const WINDOW_DAYS = 21;

const ROW = {
  result_key: "the-suite-collected-nothing-abc123",
  ticket_id: "t-1",
  ticket_external_id: "lg-carry-product-1375",
  what_was_wrong:
    "sandbox snapshot --into the live database's own directory deleted the live control-plane database",
  criterion: "",
  completed_by: "run:run_c1a755",
  discovered_by: "later_ticket",
  how_discovered:
    "a later run filed lg-carry-product-2953 against it, recorded in ticket_discoveries",
  could_a_check_have_caught_it: true,
  first_seen_at: "2026-12-10T10:00:00Z",
};

function outcome() {
  return {
    groups: [
      { workspace_slug: "loregarden", result_count: 1, results: [ROW] },
    ],
    total_results: 1,
    uncovered_by_any_criterion: 1,
    window_days: WINDOW_DAYS,
    current: {
      friction_records: 2,
      wrong_results: 1,
      uncovered_by_any_criterion: 1,
      abandoned: 0,
    },
    previous: {
      friction_records: 9,
      wrong_results: 1,
      uncovered_by_any_criterion: 1,
      abandoned: 0,
    },
    reading: "may_be_measuring_abandonment",
  };
}

function plan(): InitiativePlan {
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
    milestones: [],
    paces: [],
    window_days: WINDOW_DAYS,
    pending_proposal: null,
    nodes: [],
    critical_path: [],
    cyclic: [],
    lanes: [],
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
    drive: {
      enabled: false,
      stopped_reason: "",
      has_thread: false,
      available: true,
      last_wake: null,
    },
    friction: { groups: [], incomplete: [], total_loops: 0 },
    outcome: outcome(),
    generated_at: "2026-12-16T12:00:00Z",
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

/** The page's own 30s poll, driven with no timer: `refetchInterval: 30_000` fires exactly this. */
function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/initiatives/init1"]}>
        <TopbarPageSlotProvider>
          <TopbarCrumbs />
          <TopbarPageSlot />
          <Routes>
            <Route
              path="/initiatives/:initiativeId"
              element={<InitiativePlanPage initiativeId="init1" />}
            />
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
        // query-core writes the result into the cache synchronously, but the
        // subscribed component's render lands a tick later. Without this flush a
        // SYNCHRONOUS assertion reads the pre-poll DOM and passes under an
        // implementation that never renders the notice at all — which is what
        // would make the negative assertions below ("no second notice", "no
        // spinner") worthless. The `InitiativePlanPage.test.tsx` poll helper
        // states the same reason; this is that helper, not a second answer.
        await new Promise((resolve) => setTimeout(resolve, 0));
      }),
  };
}

async function openOutcome() {
  const user = userEvent.setup();
  const page = renderPage();
  await user.click(await screen.findByRole("tab", { name: "Outcome" }));
  return { user, ...page };
}

/** The page's own lead, verbatim — AC11 says this notice is the only failure report. */
const PLAN_LEAD = "This plan may be out of date — the last refresh failed.";
const PLAN_REASON = "the plan endpoint did not answer";

beforeEach(() => {
  jest.clearAllMocks();
  useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  useInitiativeAgentStore.setState({
    agent: "planner",
    baxterSessionByInitiative: {},
  });
  window.matchMedia = jest.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
  }));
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
  mockApi.chatTurnThinking.mockResolvedValue({
    turn_id: "t",
    content: "",
    answer: "",
    activity: "",
    seq: 0,
  });
});

// ======================================================================== //
// AC11 — LOADING: the plan's own pane, and no tab until the payload arrives
// ======================================================================== //

test("the Outcome tab is not rendered until the payload arrives, and the panel adds no skeleton of its own", async () => {
  // AC11's LOADING clause, both halves. The tab cannot be offered before there
  // is an `outcome` to render: `InitiativeOutcome` takes the roll-up as a
  // required prop, so a tab rendered during the first load either crashes on
  // `undefined` or forces a defaulted payload — and a DEFAULTED roll-up is a
  // reading band showing zeroes and the word "Not enough data" over numbers no
  // server produced, which is the unearned verdict this ticket exists to remove.
  let release: (value: InitiativePlan) => void = () => undefined;
  mockApi.initiativePlan.mockReturnValue(
    new Promise<InitiativePlan>((resolve) => {
      release = resolve;
    }),
  );

  renderPage();

  const pane = await screen.findByLabelText("Loading the plan");
  expect(pane).toHaveAttribute("aria-busy", "true");
  expect(pane.querySelectorAll(".plan-skeleton")).toHaveLength(2);
  expect(screen.queryByRole("tab", { name: "Outcome" })).toBeNull();
  // Nothing in this panel is interactive while the first-load pane is on screen.
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();

  await act(async () => {
    release(plan());
  });

  expect(
    await screen.findByRole("tab", { name: "Outcome" }),
  ).toBeInTheDocument();
  // And the panel still contributes no skeleton once it IS on screen: the only
  // two in the document were the plan's, and they are gone with the pane.
  expect(document.querySelectorAll(".plan-skeleton")).toHaveLength(0);
});

// ======================================================================== //
// AC11 — ERROR: the plan's StaleReadNotice is the only failure report
// ======================================================================== //

test("a failed refresh is reported once by the plan's own notice and leaves the rows usable", async () => {
  // AC11's ERROR clause. The panel is read-only and issues no read, so it has
  // no failure of its own to report — and the mutation that matters is a SECOND
  // report: a notice inside the panel, or a toast, telling the operator the same
  // thing twice and implying two different reads failed. `draft_survives` is
  // false here because there is nothing to draft; what must survive is the
  // ability to read and narrow what is already on screen.
  const { user, poll } = await openOutcome();
  expect(
    screen.getByRole("link", { name: "lg-carry-product-1375" }),
  ).toBeInTheDocument();

  // Every plan read from here rejects. A switch rather than `…Once`, because
  // react-query issues more than one read on mount and the extra one silently
  // consumes a `…Once` queue.
  mockApi.initiativePlan.mockRejectedValue(new ApiError(503, PLAN_REASON));
  await poll();

  // The stale notice is the plan's, carries the page's existing lead, and is
  // the ONLY failure report: exactly one notice, no second one, no retry.
  const notice = screen.getByTestId("plan-refresh-failed");
  expect(screen.getAllByTestId("plan-refresh-failed")).toHaveLength(1);
  expect(notice).toHaveTextContent(PLAN_LEAD);
  expect(notice).toHaveAttribute("role", "status");
  const panel = screen.getByRole("tabpanel");
  // The rows are still there: a failed refresh does not blank the panel.
  expect(
    within(panel).getByRole("link", { name: "lg-carry-product-1375" }),
  ).toBeInTheDocument();
  expect(within(panel).queryByRole("alert")).toBeNull();
  expect(
    within(panel).queryByRole("button", { name: /retry|dismiss/i }),
  ).toBeNull();

  // Everything on screen stays usable: the filter still narrows, which is the
  // only thing this surface can do.
  await user.type(within(panel).getByRole("textbox"), "lg-carry-product-1375");
  expect(
    within(panel).getByRole("link", { name: "lg-carry-product-1375" }),
  ).toBeInTheDocument();
});

// ======================================================================== //
// AC11 — IN FLIGHT: a background poll changes no text and shows no spinner
// ======================================================================== //

test("a background refetch of the plan poll changes no text and shows no spinner", async () => {
  // AC11's IN FLIGHT clause. There is no action to take on this surface, so a
  // refetch is not something the operator is waiting on — and the ui-design
  // stage recorded "no in-flight indicator" as an ACCEPTED LIMIT, which means a
  // later hand satisfying a states checklist by adding a spinner is departing
  // from a decision, not filling a gap. Rows stay as they are until new ones
  // replace them.
  const { poll } = await openOutcome();
  const before = screen.getByRole("tabpanel").textContent;

  // The same payload again, as the 30-second poll delivers it.
  await poll();

  expect(screen.getByRole("tabpanel").textContent).toBe(before);
  const panel = screen.getByRole("tabpanel");
  expect(panel.querySelector('[aria-busy="true"]')).toBeNull();
  expect(panel.querySelector(".plan-skeleton")).toBeNull();
  expect(within(panel).queryByText(/refreshing|loading|updating/i)).toBeNull();
  // Local state is local: the filter and the sort never wait on a read, so the
  // row the operator was reading is still the row on screen.
  expect(
    within(panel).getByRole("link", { name: "lg-carry-product-1375" }),
  ).toBeInTheDocument();
});

// ======================================================================== //
// AC8 — the tab leads to the one action the surface offers
// ======================================================================== //

test("the row's ticket id links to that ticket, which is the panel's one action", async () => {
  // AC8. The surface answers one question and leads to one action. A table of
  // ticket ids that are not links is a dead end: the operator reads that
  // something completed wrong and has no way to reach it.
  await openOutcome();

  expect(
    within(screen.getByRole("tabpanel")).getByRole("link", {
      name: "lg-carry-product-1375",
    }),
  ).toHaveAttribute("href", expect.stringContaining("lg-carry-product-1375"));
});

// ======================================================================== //
// AC11 — KEYBOARD: the tab is reached with ← / → from the Friction tab
// ======================================================================== //

test("the Outcome tab is reached with the arrow keys from the Friction tab", async () => {
  // AC11's KEYBOARD clause, first sentence: "reached with ← / → from the
  // Friction tab in the existing tablist". The tablist on this page is a plain
  // row of buttons with no key handler, so the tab is reachable by Tab and by
  // click only. Covers both directions, so a fix cannot land on one arrow.
  const user = userEvent.setup();
  renderPage();

  const friction = await screen.findByRole("tab", { name: "Friction" });
  friction.focus();
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tab", { name: "Outcome" })).toHaveAttribute(
    "aria-selected",
    "true",
  );

  const outcome = screen.getByRole("tab", { name: "Outcome" });
  outcome.focus();
  await user.keyboard("{ArrowLeft}");
  expect(screen.getByRole("tab", { name: "Friction" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});
