/**
 * Adversarial cover for the rendered Agents index (lg-verdict-outcome-137,
 * U1-U4).
 *
 * The inherited suite asserts each of the five states, each column, and the
 * alert. What it does not assert is what the operator sees when two of those
 * answers disagree, and three of its named requirements have no test at all:
 *
 * - **`row.failed` is gone, and two places read it.** `RateCell`'s fill bar is
 *   `scaleX(${row.rate})` and the pane summary is `${totalFailed} failed`,
 *   summed from the removed field. U3 names the first ("repointed at a field
 *   that still exists") and nothing covers either. The failure is not a crash:
 *   `undefined` in a template is the string "undefined", a sum of `undefined`
 *   is `NaN`, and `scaleX(NaN)` is a silently invisible bar. The summary
 *   quietly prints "0 failed" over a table showing 198 not-clean runs.
 * - **"no bare `console.error`" is a criterion with no test.** U4 requires it
 *   of the stats-failure path, and that path is the one place a developer
 *   reaches for one.
 * - **state collisions.** "Not graded yet" (U2) and the em dash while the stats
 *   are pending (U4) are different answers to different questions, and the
 *   inherited tests check each in its own render. A cell that printed "not
 *   graded yet" during the pending read would tell the operator a measurement
 *   was taken and came back empty, before the request has returned.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { MemoryRouter } from "react-router-dom";

import type { AgentRunStats, StudioAgent } from "../../../api/types";
import { AgentIndex } from "../AgentIndex";

type RuleBreaksQuery = {
  data: { breaks: Record<string, number | null>; unmeasured_runs: number } | undefined;
  isPending: boolean;
  isError: boolean;
  error: Error | null;
  refetch: jest.Mock;
};

/** AgentIndex does not accept ruleBreaks until implement; tests still pin the prop. */
type AgentIndexProps = ComponentProps<typeof AgentIndex> & {
  ruleBreaks?: RuleBreaksQuery;
};

function agent(slug: string, extra: Partial<StudioAgent> = {}): StudioAgent {
  return { slug, name: slug, description: "", built_in: true, ...extra } as StudioAgent;
}

function stat(agent_id: string, fields: Partial<AgentRunStats> & { runs: number }): AgentRunStats {
  const graded = fields.graded ?? fields.runs;
  return {
    agent_id,
    graded,
    ungraded: fields.runs - graded,
    not_clean: 0,
    observed_rate: null,
    lower_bound: null,
    upper_bound: null,
    dominant_rung: null,
    dominant_rung_count: 0,
    last_run_at: "2026-10-28T12:00:00",
    worst_stage: null,
    worst_stage_failed: 0,
    ...fields,
  } as AgentRunStats;
}

/** 133 not-clean of 296 graded: 45% (39-51%). */
const REPAIR = stat("repair", {
  runs: 296,
  not_clean: 133,
  observed_rate: 133 / 296,
  lower_bound: 0.39338,
  upper_bound: 0.506255,
  dominant_rung: "rerouted",
  dominant_rung_count: 90,
  worst_stage: "integration-merge",
  worst_stage_failed: 80,
});
/** 65 not-clean of 381 graded, 31 of its 412 finished runs ungraded. */
const SCOPER = stat("ticket_scoper", {
  runs: 412,
  graded: 381,
  not_clean: 65,
  observed_rate: 65 / 381,
  lower_bound: 0.148956,
  upper_bound: 0.230873,
  dominant_rung: "blocked",
  dominant_rung_count: 40,
});
/** Every finished run graded undeterminable or still ungraded. */
const UNGRADED = stat("my-agent", { runs: 4, graded: 0 });
/** The agent whose only graded run was not clean: a bound of 14.7%, an upper of 99.96%. */
const LONE_FAILURE = stat("sprite_artist", {
  runs: 1,
  not_clean: 1,
  observed_rate: 1,
  lower_bound: 0.146746,
  upper_bound: 0.999614,
  dominant_rung: "blocked",
  dominant_rung_count: 1,
});

const AGENTS = [
  agent("repair"),
  agent("ticket_scoper"),
  agent("sprite_artist"),
  agent("my-agent", { built_in: false }),
  agent("blog_post"),
];
const STATS = [REPAIR, SCOPER, LONE_FAILURE, UNGRADED];

function ok<T>(data: T) {
  return { data, isPending: false, isError: false, isFetching: false, error: null, refetch: jest.fn() };
}
function pending() {
  return { data: undefined, isPending: true, isError: false, isFetching: false, error: null, refetch: jest.fn() };
}
function failed() {
  return {
    data: undefined,
    isPending: false,
    isError: true, isFetching: false,
    error: new Error("boom"),
    refetch: jest.fn(),
  };
}

function renderIndex(overrides: Partial<AgentIndexProps> = {}) {
  const props: AgentIndexProps = {
    agents: ok(AGENTS),
    stats: ok(STATS),
    ruleBreaks: ok({ breaks: {}, unmeasured_runs: 0 }),
    onNewAgent: jest.fn(),
    newAgentOpen: false,
    ...overrides,
  };
  const view = render(
    <MemoryRouter>
      <AgentIndex {...props} />
    </MemoryRouter>,
  );
  return { ...view, props };
}

const table = () => screen.getByRole("table");
const bodyRows = () => within(table()).getAllByRole("row").slice(1);

// ---------------------------------------------------------------------------
// Nothing derived from the removed field reaches the screen.
// ---------------------------------------------------------------------------

describe("no figure on screen comes from a field that no longer exists", () => {
  it("prints no NaN, no undefined and no Infinity anywhere in the pane", () => {
    // `AgentRunStats.failed` is gone (S8). Two sites read it today, and both
    // fail silently rather than loudly: a template renders `undefined` as the
    // word, and a sum of `undefined` is NaN.
    const { container } = renderIndex();

    expect(container.textContent ?? "").not.toMatch(/NaN|undefined|Infinity/);
  });

  it("puts no NaN or undefined in an inline style either", () => {
    // `scaleX(NaN)` and `scaleX(undefined)` are both an invisible bar. The cell
    // still prints its percent, so the row looks right and the bar is gone.
    const { container } = renderIndex();
    const styled = [...container.querySelectorAll<HTMLElement>("[style]")];

    expect(styled.length).toBeGreaterThan(0);
    for (const element of styled) {
      expect(element.getAttribute("style") ?? "").not.toMatch(/NaN|undefined|Infinity/);
    }
  });

  it("scales every fill bar by a finite fraction between nought and one", () => {
    // U3: the bar is "repointed at a field that still exists". Whichever field
    // that is, what it draws is a proportion, so the argument must be in range
    // — a bar at scaleX(133) is 133 times the width of its track.
    renderIndex();
    const scales = [...table().querySelectorAll<HTMLElement>("[style*='scale']")].map((element) =>
      Number.parseFloat(/scaleX\(([^)]+)\)/.exec(element.getAttribute("style") ?? "")?.[1] ?? "x"),
    );

    expect(scales.length).toBeGreaterThan(0);
    for (const scale of scales) {
      expect(Number.isFinite(scale)).toBe(true);
      expect(scale).toBeGreaterThanOrEqual(0);
      expect(scale).toBeLessThanOrEqual(1);
    }
  });

  it("does not summarise 198 not-clean runs as none", () => {
    // The pane summary is `… finished runs · ${totalFailed} failed`, summed
    // from the removed field. `row.failed ?? 0` makes that sum zero, which is
    // not a crash and not a blank — it is a confident wrong number above a
    // table that disagrees with it, which is the worst of the three.
    const { container } = renderIndex();
    const summary = container.textContent ?? "";
    const notClean = STATS.reduce((sum, row) => sum + row.not_clean, 0);

    expect(notClean).toBe(199);
    expect(summary).not.toMatch(/\b0 failed\b/);
    for (const [, printed] of summary.matchAll(/([\d,]+) (?:failed|not clean)/g)) {
      expect(Number(printed.replaceAll(",", ""))).toBe(notClean);
    }
  });
});

// ---------------------------------------------------------------------------
// State collisions: two right answers to two different questions.
// ---------------------------------------------------------------------------

describe("the states do not borrow each other's words", () => {
  it.each([
    ["pending", pending],
    ["failed", failed],
  ])("claims no agent has never run while the stats are %s", (_label, query) => {
    // The one cell in the table that can state a FACT it has not been told. Both
    // the pending and the failed read leave every row at zero runs and a null
    // last-run, which is indistinguishable from an agent that genuinely never
    // ran — so the cell has to be gated on the read having returned, and it is
    // the same gate for both states. Ungated, every agent on the index reads
    // "never" for as long as the request is in flight, and permanently if it
    // fails.
    renderIndex({ stats: query() });

    expect(screen.queryByText("never")).not.toBeInTheDocument();
    expect(bodyRows()).toHaveLength(AGENTS.length);
  });

  it("does not say a measurement came back empty before it came back at all", () => {
    // Belt and braces, and recorded as such: "not graded yet" is structurally
    // unreachable in the pending state, because `statsReady` keeps `RateCell`
    // from rendering at all and every row is at zero runs besides. No single
    // edit makes this fail, which is exactly why it is worth saying out loud —
    // an implementation that reads the rate before the run count, or drops the
    // `statsReady` gate, is relying on the other one to hold.
    renderIndex({ stats: pending() });

    expect(screen.queryByText(/not graded yet/i)).not.toBeInTheDocument();
    expect(screen.getByRole("table")).toBeInTheDocument();
  });

  it("names the failed outcomes read in the table, not only in a toast", () => {
    renderIndex({ stats: failed() });

    expect(screen.getByRole("alert")).toHaveTextContent(/did not load/);
    expect(screen.queryByText(/not graded yet/i)).not.toBeInTheDocument();
  });

  it("keeps an agent that never ran apart from one whose runs are ungraded", () => {
    // Three distinct facts, three distinct cells: never ran, ran and nothing is
    // graded, ran and the rate is a measured zero.
    renderIndex();
    const text = (slug: string) =>
      bodyRows()
        .find((row) => within(row).getByRole("rowheader").textContent?.includes(slug))
        ?.textContent ?? "";

    expect(text("blog_post")).toMatch(/never/);
    expect(text("my-agent")).toMatch(/not graded yet/i);
    expect(text("my-agent")).not.toMatch(/never/);
  });

  it("reports a failed stats read without writing to the console", () => {
    // U4 names this: "with no bare console.error". A surface that logs instead
    // of rendering is a failure nobody sees — the operator gets a table that
    // simply cannot rank, and the reason is in a devtools pane they never open.
    const spy = jest.spyOn(console, "error").mockImplementation(() => {});
    try {
      renderIndex({ stats: failed() });

      expect(spy).not.toHaveBeenCalled();
    } finally {
      spy.mockRestore();
    }
  });
});

// ---------------------------------------------------------------------------
// The keyboard and the sort state.
// ---------------------------------------------------------------------------

describe("the sort state the accessibility tree reports", () => {
  it("marks exactly one column as sorted, and the rest as none", () => {
    // `aria-sort` on two headers at once tells a screen-reader user the table
    // is sorted two ways, and the one it reads first is arbitrary.
    renderIndex();
    const sorted = within(table())
      .getAllByRole("columnheader")
      .map((header) => header.getAttribute("aria-sort"))
      .filter((value) => value && value !== "none");

    expect(sorted).toHaveLength(1);
  });

  it("moves the sorted column when another header is used, leaving one behind", async () => {
    renderIndex();
    const headers = within(table()).getAllByRole("columnheader");

    await userEvent.click(within(headers[1]).getByRole("button"));
    const sorted = headers.filter((header) => {
      const value = header.getAttribute("aria-sort");
      return value && value !== "none";
    });

    expect(sorted).toEqual([headers[1]]);
  });

  it("leaves tab order to the document, with no positive tabindex", () => {
    // U4: "tab order is unchanged and nothing is mouse-only". A positive
    // tabindex moves a control ahead of everything on the page, not just here.
    const { container } = renderIndex();

    for (const element of container.querySelectorAll("[tabindex]")) {
      expect(Number(element.getAttribute("tabindex"))).toBeLessThanOrEqual(0);
    }
  });

  it("keeps the interval readable after filtering, with no cell left half-drawn", async () => {
    // Order dependency: the rows are re-derived on every keystroke, and a cell
    // that memoised its interval against a stale row index prints another
    // agent's numbers.
    renderIndex();

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter agents" }), "repair");

    expect(bodyRows()).toHaveLength(1);
    expect(table().textContent ?? "").toMatch(/39\s*[–-]\s*51\s*%/);
    expect(table().textContent ?? "").not.toMatch(/NaN|undefined/);
  });
});

// ---------------------------------------------------------------------------
// The row the alert exists for: one run, and it was not clean.
// ---------------------------------------------------------------------------

describe("an agent whose only graded run was not clean", () => {
  it("prints its rate with an interval that reaches almost the whole scale", () => {
    // The mirror of the inherited one-clean-run case, and the one the alert
    // fires on. Its interval is 15-100%: the figure is real and the evidence is
    // one run, and the cell has to say both.
    renderIndex();
    const row = bodyRows().find((candidate) =>
      within(candidate).getByRole("rowheader").textContent?.includes("sprite_artist"),
    );

    expect(row?.textContent ?? "").toMatch(/100\s*%/);
    expect(row?.textContent ?? "").toMatch(/15\s*[–-]\s*100\s*%/);
  });

  it("is flagged, because 15% is what its credible lower bound prints as", () => {
    renderIndex();
    const row = bodyRows().find((candidate) =>
      within(candidate).getByRole("rowheader").textContent?.includes("sprite_artist"),
    );

    expect(row).toHaveClass("is-alert");
  });

  it("does not outrank an agent measured over three hundred runs", () => {
    // Its lower bound is 14.7% against repair's 39.3%. Ranking on the printed
    // rate puts a single run at the top of the table.
    renderIndex();
    const first = within(bodyRows()[0]).getByRole("rowheader").textContent ?? "";

    expect(first).toContain("repair");
  });
});
