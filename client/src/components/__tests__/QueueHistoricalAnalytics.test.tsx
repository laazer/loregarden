/**
 * Run Performance History, including the not-applicable rate arm.
 *
 * lg-code-knowledge-1335, criteria 8, 9 and 10. The server's rates become
 * `float | None`, so a work type with runs in the window and none in the last
 * seven reports `last_7_days_success_rate: null` rather than `0`. In JS
 * `null < 0.85` is `true`, so before this change such a type was graded
 * 'poor', drawn with an empty success bar, and told "⚠️ Success rate needs
 * attention" for runs that never happened.
 *
 * Measured live 2026-11-24: `work_item_type` holds exactly 5 values; at
 * range=30d the cards carry 601/591/409/372/94 runs and `task` has 601 with 0
 * in the last 7 days. So 1 of 5 cards reaches the new arm today, under the
 * 12-card ceiling — no table, grouping, filter or pagination is added.
 */

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { QueueHistoricalAnalytics, type RunMetrics } from "../QueueHistoricalAnalytics";

function metric(overrides: Partial<RunMetrics> = {}): RunMetrics {
  return {
    ticket_type: "feature",
    count: 42,
    avg_duration_seconds: 245,
    min_duration_seconds: 50,
    max_duration_seconds: 420,
    success_rate: 0.9,
    successes: 38,
    failures: 4,
    last_7_days_count: 8,
    last_7_days_success_rate: 0.75,
    last_7_days_successes: 6,
    last_7_days_failures: 2,
    ...overrides,
  };
}

/** Live `task` at range=30d: 601 runs in the window, 0 in the last seven. */
function liveTask(overrides: Partial<RunMetrics> = {}): RunMetrics {
  return metric({
    ticket_type: "task",
    count: 601,
    successes: 560,
    failures: 41,
    success_rate: 0.9318,
    last_7_days_count: 0,
    last_7_days_success_rate: null,
    last_7_days_successes: 0,
    last_7_days_failures: 0,
    ...overrides,
  });
}

const fetchMock = jest.fn();

const ok = (metrics: RunMetrics[]) => ({ ok: true, status: 200, json: async () => ({ metrics }) });
const refused = (detail: string) => ({
  ok: false,
  status: 500,
  statusText: "Internal Server Error",
  text: async () => JSON.stringify({ detail }),
});
const requested = () => fetchMock.mock.calls.map(([url]) => String(url).replace(/^https?:\/\/[^/]+/, ""));
const summary = (label: string) =>
  screen.getByText(label).closest(".summary-card")!.querySelector(".summary-value")!.textContent;
const row = (label: string) =>
  screen.getByText(label).closest(".metric-row")!.querySelector(".metric-value")!.textContent;

beforeEach(() => {
  fetchMock.mockReset().mockResolvedValue(ok([metric()]));
  global.fetch = fetchMock;
});

describe("what it asks for", () => {
  it("is the last 7 days across every workspace, unless told otherwise", async () => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    expect(requested()).toEqual(["/api/parallel/analytics?range=7d"]);
    expect(screen.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "true");
  });

  it("is one workspace when given one", async () => {
    render(<QueueHistoricalAnalytics workspaceId="ws-1" />);
    await screen.findByText("feature");
    expect(requested()).toEqual(["/api/parallel/workspace/ws-1/analytics?range=7d"]);
  });

  it.each([
    ["Last 30 days", "30d"],
    ["Last 90 days", "90d"],
  ])("becomes %s when that is chosen", async (name, range) => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    fetchMock.mockResolvedValue(ok([metric({ ticket_type: "bug" })]));

    await userEvent.click(screen.getByRole("button", { name }));
    expect(await screen.findByText("bug")).toBeInTheDocument();
    expect(screen.queryByText("feature")).not.toBeInTheDocument();
    expect(requested()[1]).toBe(`/api/parallel/analytics?range=${range}`);
    expect(screen.getByRole("button", { name })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "false");
  });

  it("shows the range chosen last, however late an earlier answer arrives", async () => {
    let answerFirst: (response: unknown) => void = () => {};
    fetchMock.mockReturnValueOnce(new Promise((resolve) => (answerFirst = resolve)));
    render(<QueueHistoricalAnalytics />);
    fetchMock.mockResolvedValue(ok([metric({ ticket_type: "bug" })]));
    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));
    await screen.findByText("bug");

    await act(async () => answerFirst(ok([metric({ ticket_type: "milestone" })])));
    expect(screen.getByText("bug")).toBeInTheDocument();
    expect(screen.queryByText("milestone")).not.toBeInTheDocument();
  });

  it("stays loading when an abandoned range fails first", async () => {
    let failFirst: (reason: Error) => void = () => {};
    fetchMock.mockReturnValueOnce(new Promise((_resolve, reject) => (failFirst = reject)));
    render(<QueueHistoricalAnalytics />);
    fetchMock.mockReturnValue(new Promise(() => {}));
    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));

    await act(async () => failFirst(new Error("gone")));
    expect(screen.getAllByTestId("analytics-card-skeleton")).toHaveLength(3);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("is not replaced by an abandoned range's late failure", async () => {
    let failFirst: (reason: Error) => void = () => {};
    fetchMock.mockReturnValueOnce(new Promise((_resolve, reject) => (failFirst = reject)));
    render(<QueueHistoricalAnalytics />);
    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));
    await screen.findByText("feature");

    await act(async () => failFirst(new Error("gone")));
    expect(screen.getByText("feature")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("a ticket type's card", () => {
  it("shows its figures", async () => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    expect(row("Total Runs")).toBe("42");
    expect(row("Avg Duration")).toBe("4m");
    expect(row("Range")).toBe("50s — 7m");
    expect(row("Last 7 Days")).toBe("8 runs (75%)");
  });

  it.each([
    [1, "excellent"],
    [0.95, "excellent"],
    [0.94, "good"],
    [0.85, "good"],
    [0.84, "fair"],
    [0.75, "fair"],
    [0.74, "poor"],
  ])("grades a success rate of %p as %s", async (success_rate, grade) => {
    fetchMock.mockResolvedValue(ok([metric({ success_rate })]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    const badge = container.querySelector(".success-badge")!;
    expect(badge).toHaveClass(grade);
    expect(badge).toHaveTextContent(`${Math.round(success_rate * 100)}%`);
    expect(container.querySelector(".success-fill")).toHaveClass(grade);
  });

  it.each([
    [{ avg_duration_seconds: 119, success_rate: 0.9 }, ["⚡ Fast execution"]],
    [{ avg_duration_seconds: 120, success_rate: 0.95 }, ["✓ Highly reliable"]],
    [{ avg_duration_seconds: 120, success_rate: 0.85 }, []],
    [{ avg_duration_seconds: 120, success_rate: 0.84 }, ["⚠️ Success rate needs attention"]],
  ])("remarks on %p with %p", async (figures, remarks) => {
    fetchMock.mockResolvedValue(ok([metric(figures)]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    expect([...container.querySelectorAll(".insight")].map((el) => el.textContent)).toEqual(remarks);
  });
});

/**
 * Criterion 9. Every assertion here names the wrong implementation it kills,
 * because `null` and `0` render identically under most of them: `Math.round(
 * null * 100)` is `0`, `null < 0.85` is `true`, and `progressFillStyle(null *
 * 100)` is a zero-width bar. Each of those is a plausible number for runs
 * that never happened.
 */
describe("a rate that does not exist", () => {
  it("renders the app's muted em-dash and not the string N/A", async () => {
    fetchMock.mockResolvedValue(ok([liveTask()]));
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    const dash = screen.getByText("—");
    expect(dash).toHaveClass("studio-index-muted");
    // The reference project's answer is `N/A`; this app already answers this
    // question with the dash at studio/AgentIndex.tsx:56, and a second
    // spelling for one state is the thing criterion 9 refuses.
    expect(screen.queryByText("N/A")).not.toBeInTheDocument();
  });

  it("says why, in a name a screen reader can read", async () => {
    fetchMock.mockResolvedValue(ok([liveTask()]));
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // "—" alone tells a screen reader nothing, and `title` is unreachable by
    // keyboard, so the reason is an accessible name.
    const dash = screen.getByLabelText(/no runs in the last 7 days/i);
    expect(dash).toHaveTextContent("—");
  });

  it("still reports how many runs there were", async () => {
    fetchMock.mockResolvedValue(ok([liveTask()]));
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // Criterion 8: the operator must learn the 30d figure beside it is the
    // one to read, so the zero count stays visible rather than being replaced
    // by the dash.
    expect(row("Last 7 Days")).toContain("0 runs");
    expect(row("Total Runs")).toBe("601");
  });

  it("prints no grade on the card whose window rate is missing", async () => {
    fetchMock.mockResolvedValue(ok([liveTask({ success_rate: null })]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    const badge = container.querySelector(".success-badge")!;
    // `getSuccessColor(null)` returns 'poor', because `null >= 0.95` is false
    // all the way down. A card for runs that never happened must carry none
    // of the four grades.
    for (const grade of ["excellent", "good", "fair", "poor"]) {
      expect(badge).not.toHaveClass(grade);
    }
    expect(badge).toHaveTextContent("—");
  });

  it("draws no success bar, because a 0% bar reads as total failure", async () => {
    fetchMock.mockResolvedValue(ok([liveTask({ success_rate: null })]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // `progressFillStyle(null * 100)` clamps NaN to 0 and draws an empty
    // track — visually identical to a type that failed every run.
    expect(container.querySelector(".success-fill")).toBeNull();
  });

  it("prints none of the three insights", async () => {
    fetchMock.mockResolvedValue(
      ok([liveTask({ success_rate: null, avg_duration_seconds: 60 })]),
    );
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // `null < 0.85` is true in JS, so the concerning insight fires on a null
    // rate unless the arm is added explicitly — named in the risk list
    // because it is invisible in review.
    expect(container.querySelectorAll(".insight")).toHaveLength(0);
    expect(screen.queryByText("⚠️ Success rate needs attention")).not.toBeInTheDocument();
    expect(screen.queryByText("✓ Highly reliable")).not.toBeInTheDocument();
  });

  it("keeps the duration insight for a card whose rate is missing", async () => {
    fetchMock.mockResolvedValue(ok([liveTask({ avg_duration_seconds: 60 })]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // The control for the test above: only the rate is unmeasured, and
    // suppressing every insight would discard a measurement that exists.
    // Here `success_rate` is 0.9318 and only the last-7-days rate is null.
    expect([...container.querySelectorAll(".insight")].map((el) => el.textContent)).toEqual([
      "⚡ Fast execution",
    ]);
  });
});

describe("the summary", () => {
  it("weighs each type by how many runs it had", async () => {
    fetchMock.mockResolvedValue(
      ok([
        metric({ ticket_type: "task", count: 99, success_rate: 1, avg_duration_seconds: 60 }),
        metric({ ticket_type: "bug", count: 1, success_rate: 0, avg_duration_seconds: 6060 }),
      ]),
    );
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");
    expect(summary("Overall Success Rate")).toBe("99%");
    expect(summary("Average Run Duration")).toBe("2m");
    expect(summary("Total Runs Completed")).toBe("100");
    expect(summary("Ticket Types Tracked")).toBe("2");
  });

  it("drops a type with no rate from the numerator AND the denominator", async () => {
    fetchMock.mockResolvedValue(
      ok([
        liveTask({ count: 601, success_rate: null }),
        metric({ ticket_type: "bug", count: 99, success_rate: 1 }),
      ]),
    );
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // Coercing the null to 0 lets `task`'s 601 runs — the largest weight in
    // the live set — drag the headline from 100% to 14%. Keeping its count in
    // the denominator alone does the same thing more quietly.
    expect(summary("Overall Success Rate")).toBe("100%");
    // And the run total is unaffected: 601 runs happened, they just have no
    // rate. A summary that dropped them from `Total Runs Completed` too would
    // make the page disagree with the cards above it.
    expect(summary("Total Runs Completed")).toBe("700");
  });

  it("states how many types it excluded, with the real count", async () => {
    fetchMock.mockResolvedValue(
      ok([
        liveTask({ success_rate: null }),
        metric({ ticket_type: "bug", count: 99, success_rate: 1 }),
      ]),
    );
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // Criterion 9 pins the behaviour, not the wording: the exclusion is
    // visible beside the number, and the count is the actual one (1 of 2
    // here, 1 of 5 live today) rather than the criterion's example.
    const card = screen.getByText("Overall Success Rate").closest(".summary-card")!;
    expect(card).toHaveTextContent(/1 of 2 types/);
  });

  it("says nothing about exclusions when every type has a rate", async () => {
    fetchMock.mockResolvedValue(ok([metric(), metric({ ticket_type: "bug" })]));
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");

    // A permanent "0 of 2 types" line is a sentence about nothing on every
    // render — the same defect as a zero-episode row in a report.
    const card = screen.getByText("Overall Success Rate").closest(".summary-card")!;
    expect(card).not.toHaveTextContent(/of 2 types/);
  });

  it("has no headline rate at all when no type has one", async () => {
    fetchMock.mockResolvedValue(ok([liveTask({ success_rate: null })]));
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("task");

    // The empty-denominator case of the weighted mean, one level up. `0 / 0`
    // here would print "NaN%" and a guard returning 0 would print "0%" for a
    // set nothing was measured over.
    const card = screen.getByText("Overall Success Rate").closest(".summary-card")!;
    expect(card.querySelector(".summary-value")).toHaveTextContent("—");
    expect(card).not.toHaveTextContent("NaN");
    expect(card).not.toHaveTextContent("0%");
  });
});

/** Criterion 4's client half: the card is keyed off a sentinel, not the null. */
describe("a work type the ticket never carried", () => {
  it("renders a card that names the absence rather than a value", async () => {
    fetchMock.mockResolvedValue(
      ok([metric({ ticket_type: null, count: 3 }), metric({ ticket_type: "bug" })]),
    );
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("bug");

    const titles = [...container.querySelectorAll(".ticket-type")].map((el) => el.textContent);
    expect(titles).toHaveLength(2);
    // Not the string the server used to synthesise, not the null rendered as
    // nothing, and not React's "null". The card must still say what it is.
    expect(titles).not.toContain("unknown");
    expect(titles).not.toContain("null");
    expect(titles).not.toContain("");
    expect(titles.filter((t) => t !== "bug")[0]).toBeTruthy();
  });
});

describe("with nothing to show", () => {
  const noSummary = () => expect(screen.queryByText("Overall Success Rate")).not.toBeInTheDocument();

  it("draws three skeleton cards while the answer is on the wire", async () => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("Overall Success Rate");
    fetchMock.mockReturnValue(new Promise(() => {}));

    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));

    // Criterion 10 state 1: the card shape is known and a request fires on
    // every range click, so the wait is a skeleton rather than a line of
    // prose. A skeleton has no readable content by design, which is why the
    // count is asserted through a test id — the same shape as
    // `ui/PaneSkeleton`'s own `data-testid`.
    expect(screen.getAllByTestId("analytics-card-skeleton")).toHaveLength(3);
    expect(screen.queryByText("Loading analytics...")).not.toBeInTheDocument();
    expect(screen.queryByText("feature")).not.toBeInTheDocument();
    noSummary();
  });

  it("announces the wait once, politely", async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    render(<QueueHistoricalAnalytics />);

    // Three bare divs say nothing to a screen reader; the wait is announced
    // by the region, as `PaneSkeleton` does it.
    const status = screen.getByRole("status");
    expect(status).toHaveAttribute("aria-busy", "true");
    expect(within(status).getAllByTestId("analytics-card-skeleton")).toHaveLength(3);
    expect(status).toHaveAccessibleName(/analytics/i);
  });

  it("keeps the range selector usable while a request is in flight", async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    render(<QueueHistoricalAnalytics />);

    // Criterion 10 state 4: the stale-answer `current` guard already covers a
    // late response, so disabling the buttons would only strand the operator
    // on a request that never returns.
    for (const name of ["Last 7 days", "Last 30 days", "Last 90 days"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
  });

  it("does not refire when the already-active range is clicked", async () => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    expect(requested()).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: "Last 7 days" }));

    // Criterion 10 state 4: what stops a second click firing the action
    // twice. `setTimeRange` to the same value is a no-op for React, so this
    // passes today — pinned so a refactor to an `attempt`-style counter
    // cannot quietly turn every click into a fetch.
    expect(requested()).toHaveLength(1);
  });

  it("leaves the cards out of the tab order, because they lead nowhere", async () => {
    fetchMock.mockResolvedValue(ok([metric(), metric({ ticket_type: "bug" })]));
    const { container } = render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");

    // Criterion 10 state 5. Linking each card to the runs it summarises is a
    // real improvement and was left out deliberately; a focusable card that
    // does nothing is worse than a non-focusable one.
    for (const card of container.querySelectorAll(".analytics-card")) {
      expect(card).not.toHaveAttribute("tabindex");
      expect(card).not.toHaveAttribute("role", "button");
    }
  });

  it("says there is no history when there is none, in words the dash does not use", async () => {
    fetchMock.mockResolvedValue(ok([]));
    render(<QueueHistoricalAnalytics />);
    expect(await screen.findByText("No run history available yet")).toBeInTheDocument();
    noSummary();

    // Criterion 10 state 2: zero cards means nothing ran; a card with a dash
    // means this type ran but not lately. The two must not read alike.
    expect(screen.queryByText("—")).not.toBeInTheDocument();
    expect(screen.queryByText(/no runs in the last 7 days/i)).not.toBeInTheDocument();
  });

  it("shows the server's reason for a failure, never the empty state, and retries", async () => {
    fetchMock.mockResolvedValue(refused("Could not retrieve analytics: disk I/O error"));
    render(<QueueHistoricalAnalytics />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not retrieve analytics: disk I/O error");
    expect(screen.queryByText("No run history available yet")).not.toBeInTheDocument();
    expect(screen.queryByTestId("analytics-card-skeleton")).not.toBeInTheDocument();

    fetchMock.mockResolvedValue(ok([metric()]));
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("feature")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("drops the figures of a range that loaded when the next one fails", async () => {
    render(<QueueHistoricalAnalytics />);
    await screen.findByText("feature");
    fetchMock.mockRejectedValue(new Error("Failed to fetch"));

    await userEvent.click(screen.getByRole("button", { name: "Last 90 days" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to fetch");
    await waitFor(noSummary);
    expect(screen.queryByText("feature")).not.toBeInTheDocument();
  });
});
