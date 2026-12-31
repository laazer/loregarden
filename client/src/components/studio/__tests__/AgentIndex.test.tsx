/**
 * Agent Studio's Agents index: which agent's prompt most needs reading, and is
 * that judgement resting on enough runs to act on? (lg-verdict-outcome-137,
 * U1-U4.)
 *
 * The answer the table used to give was `failed / runs` over `RunStatus` — two
 * levels, undamped — faded below ten runs by a client-side step function. It
 * now renders the server's observed four-rung posterior: the not-clean rate
 * with its 95% credible interval as TEXT in the cell, the dominant non-clean
 * rung with its count, and no damping of its own. The interval's width is what
 * replaces the fade.
 *
 * Column order, pinned by position rather than by header copy. Seven headers;
 * the first is the agent name, which each body row carries as its rowheader, so
 * `cells()` (the row's `<td>`s) is indexed from the second:
 *   th Agent · 0 Runs · 1 Rule breaks · 2 rate + interval · 3 dominant rung ·
 *   4 fails most at · 5 last run
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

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

const AGENTS = [
  agent("repair"),
  agent("ticket_scoper"),
  agent("python_reviewer"),
  agent("blog_post"),
  agent("my-agent", { built_in: false }),
];

/** repair: 133 not-clean of 296 graded → 45% (39-51%). */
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
/** ticket_scoper: a lower bound of 14.9%, which prints as 15% and is flagged. */
const SCOPER = stat("ticket_scoper", {
  runs: 412,
  graded: 381,
  not_clean: 65,
  observed_rate: 65 / 381,
  lower_bound: 0.148956,
  upper_bound: 0.230873,
  dominant_rung: "blocked",
  dominant_rung_count: 40,
  worst_stage: "triage",
  worst_stage_failed: 12,
});
/** python_reviewer: 0 not-clean of 1 graded. Mean 25%, lower bound ~0%. */
const THIN = stat("python_reviewer", {
  runs: 1,
  not_clean: 0,
  observed_rate: 0,
  lower_bound: 0.000386,
  upper_bound: 0.853254,
});
/** my-agent: finished runs, none of them graded yet. */
const UNGRADED = stat("my-agent", { runs: 4, graded: 0, last_run_at: "2026-10-20T12:00:00" });

const STATS: AgentRunStats[] = [REPAIR, SCOPER, THIN, UNGRADED];

function ok<T>(data: T) {
  return { data, isPending: false, isError: false, isFetching: false, error: null, refetch: jest.fn() };
}

function failed() {
  return { data: undefined, isPending: false, isError: true, isFetching: false, error: new Error("boom"), refetch: jest.fn() };
}

const RULE_BREAKS: Record<string, number> = {
  repair: 4,
  ticket_scoper: 1,
  python_reviewer: 0,
  "my-agent": 0,
  blog_post: 0,
};

function renderIndex(overrides: Partial<AgentIndexProps> = {}) {
  const props: AgentIndexProps = {
    agents: ok(AGENTS),
    stats: ok(STATS),
    ruleBreaks: ok({ breaks: RULE_BREAKS, unmeasured_runs: 0 }),
    onNewAgent: jest.fn(),
    newAgentOpen: false,
    ...overrides,
  };
  render(
    <MemoryRouter>
      <AgentIndex {...props} />
    </MemoryRouter>,
  );
  return props;
}

const table = () => screen.getByRole("table");
const bodyRows = () => within(table()).getAllByRole("row").slice(1);
const slugs = () =>
  bodyRows().map((row) => within(row).getByRole("rowheader").querySelector("a")?.textContent);
const cells = (slug: string) => {
  const row = bodyRows().find(
    (candidate) => within(candidate).getByRole("rowheader").querySelector("a")?.textContent === slug,
  );
  if (!row) throw new Error(`no row for ${slug}`);
  return [...row.querySelectorAll("td")];
};

// ---------------------------------------------------------------------------
// U1 — the table: 7 columns, 6 of them sortable, one naming the rung.
// ---------------------------------------------------------------------------

describe("the table", () => {
  it("has seven column headers, six of them sortable", () => {
    renderIndex();
    const headers = within(table()).getAllByRole("columnheader");

    expect(headers).toHaveLength(7);
    for (const header of headers) expect(header).toHaveAttribute("scope", "col");
    // The dominant-rung column is deliberately not sortable: sorting a
    // categorical label answers no question, and sorting it by its count would
    // re-rank what the rate column already ranks.
    expect(headers.flatMap((h) => [...h.querySelectorAll("button")])).toHaveLength(6);
  });

  it("replaces Not clean with a Rule breaks column linking to the Rules tab", () => {
    renderIndex();

    expect(screen.getByRole("columnheader", { name: "Rule breaks" })).toBeInTheDocument();
    expect(screen.queryByRole("columnheader", { name: "Not clean" })).toBeNull();
    expect(screen.getByRole("columnheader", { name: "Not-clean rate" })).toBeInTheDocument();
    const repair = within(cells("repair")[1]).getByRole("link");
    expect(repair).toHaveTextContent("4");
    expect(repair).toHaveAttribute("href", "/studio/agents/repair?tab=rules");
    const never = within(cells("blog_post")[1]).getByRole("link");
    expect(never).toHaveTextContent("0");
    expect(never).toHaveAttribute("href", "/studio/agents/blog_post?tab=rules");
  });

  it("sorts Rule breaks descending on the first click", async () => {
    renderIndex();
    const header = screen.getByRole("columnheader", { name: "Rule breaks" });
    await userEvent.click(within(header).getByRole("button"));
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(slugs()[0]).toBe("repair");
  });

  it("names the dominant non-clean rung and how often it happened", () => {
    renderIndex();

    expect(cells("repair")[3]).toHaveTextContent("rerouted");
    expect(cells("repair")[3]).toHaveTextContent("90");
    expect(cells("ticket_scoper")[3]).toHaveTextContent("blocked");
  });

  it("leaves the rung cell empty-handed rather than printing a zero", () => {
    renderIndex();

    expect(cells("python_reviewer")[3]).toHaveTextContent("—");
  });

  it("opens with the worst credible lower bound first, each name a link to its editor", () => {
    renderIndex();

    // Nothing graded ranks below everything graded; among those, more runs first.
    expect(slugs()).toEqual(["repair", "ticket_scoper", "python_reviewer", "my-agent", "blog_post"]);
    expect(screen.getByRole("link", { name: "repair" })).toHaveAttribute(
      "href",
      "/studio/agents/repair",
    );
  });

  it("re-sorts from a header, and says which way", async () => {
    renderIndex();
    const runs = within(table()).getAllByRole("columnheader")[1];

    await userEvent.click(within(runs).getByRole("button"));
    expect(runs).toHaveAttribute("aria-sort", "descending");
    expect(slugs()[0]).toBe("ticket_scoper");
    await userEvent.click(within(runs).getByRole("button"));
    expect(runs).toHaveAttribute("aria-sort", "ascending");
  });
});

// ---------------------------------------------------------------------------
// U2 — what the rate cell prints.
// ---------------------------------------------------------------------------

describe("the rate cell", () => {
  it("prints the observed percent and its credible interval as text", () => {
    // In the cell's own text content, never in a title or tooltip only: a
    // keyboard user and the accessibility tree get the interval too.
    renderIndex();
    const text = cells("repair")[2].textContent ?? "";

    expect(text).toMatch(/45\s*%/);
    expect(text).toMatch(/39\s*[–-]\s*51\s*%/);
  });

  it("does not hide the interval in an attribute", () => {
    renderIndex();
    const cell = cells("repair")[2];

    for (const element of [cell, ...cell.querySelectorAll("*")]) {
      expect(element.getAttribute("title") ?? "").not.toMatch(/39/);
    }
  });

  it("rates an agent over its graded runs, not its finished ones", () => {
    // ticket_scoper: 65 not-clean of 381 graded is 17%; of 412 finished it
    // would print 16%.
    renderIndex();

    expect(cells("ticket_scoper")[2].textContent ?? "").toMatch(/17\s*%/);
  });

  it("shows the ungraded count beside the run count, muted", () => {
    renderIndex();
    const runs = cells("ticket_scoper")[0];

    expect(runs).toHaveTextContent("412");
    expect(runs).toHaveTextContent(/31\s*ungraded/);
    expect(runs.querySelector(".studio-index-muted")).not.toBeNull();
  });

  it("says an agent is not graded yet rather than printing 0%", () => {
    // "Nothing measured" and "measured, nothing wrong" are different answers.
    renderIndex();
    const rate = cells("my-agent")[2];

    expect(rate).toHaveTextContent(/not graded yet/i);
    expect(rate.textContent).not.toMatch(/0\s*%/);
  });

  it("keeps the em dash for an agent with no finished run", () => {
    renderIndex();

    expect(cells("blog_post")[2]).toHaveTextContent("—");
  });
});

// ---------------------------------------------------------------------------
// U3 — the alert, and no stale copy naming a run threshold.
// ---------------------------------------------------------------------------

describe("the failure alert and the footer", () => {
  it("flags the agents whose printed lower bound reaches the threshold", () => {
    renderIndex();

    expect(cells("repair")[0].closest("tr")).toHaveClass("is-alert");
    expect(cells("ticket_scoper")[0].closest("tr")).toHaveClass("is-alert");
  });

  it("does not flag an agent whose single run was clean, though its mean is 25%", () => {
    renderIndex();

    expect(cells("python_reviewer")[0].closest("tr")).not.toHaveClass("is-alert");
  });

  it("names no run threshold in the footer", () => {
    // The sentence that said "a rate from fewer than 10 finished runs is faded
    // and ranks last" must not survive the constant it described.
    renderIndex();

    expect(document.body.textContent ?? "").not.toMatch(
      /fewer than \d+|finished runs is faded|ranks last|faded/i,
    );
  });

  it("names the agents that have never run", () => {
    renderIndex();

    expect(screen.getByText(/never run: blog_post\./)).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// U4 — the five states, the keyboard, and the action controls.
// ---------------------------------------------------------------------------

describe("the five states", () => {
  it("shows a list skeleton while the agents load", () => {
    renderIndex({ agents: { data: undefined, isPending: true, isError: false, isFetching: false, error: null, refetch: jest.fn() } });

    expect(screen.getByTestId("pane-skeleton")).toBeInTheDocument();
  });

  it("shows an em dash while the stats are still pending, with no second spinner", () => {
    renderIndex({ stats: { data: undefined, isPending: true, isError: false, isFetching: false, error: null, refetch: jest.fn() } });

    expect(screen.queryByTestId("pane-skeleton")).not.toBeInTheDocument();
    expect(cells("repair")[2]).toHaveTextContent("—");
  });

  it("says what to do when there are no agents at all", () => {
    renderIndex({ agents: ok([]), stats: ok([]) });

    expect(screen.getByText(/No agents yet/)).toBeInTheDocument();
  });

  it("keeps a failed agent list apart from an empty one", () => {
    renderIndex({ agents: failed() });

    expect(screen.getByRole("alert")).toHaveTextContent("Agents didn’t load");
  });

  it("warns when Rule-break counts fail and prints an em dash in that column", async () => {
    const ruleBreaks = failed();
    renderIndex({ ruleBreaks });

    expect(screen.getByRole("alert")).toHaveTextContent("Rule-break counts did not load");
    expect(cells("repair")[1]).toHaveTextContent("—");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(ruleBreaks.refetch).toHaveBeenCalled();
  });

  it("says how many past runs no count covers, and an agent with none measured has no zero", () => {
    renderIndex({ ruleBreaks: ok({ breaks: { repair: null, blog_post: 0 }, unmeasured_runs: 1204 }) });

    expect(screen.getByRole("status")).toHaveTextContent(
      "1,204 past runs are not measured yet, so rule-break counts may be low.",
    );
    expect(cells("repair")[1]).toHaveTextContent("Not measured");
    expect(cells("blog_post")[1]).toHaveTextContent("0");
  });

  it("says nothing about unmeasured runs when every one is counted", () => {
    renderIndex();

    expect(screen.queryByText(/not measured yet/)).toBeNull();
  });

  it("says Rule-break counts are loading, apart from the failed em dash", () => {
    renderIndex({
      ruleBreaks: { data: undefined, isPending: true, isError: false, isFetching: false, error: null, refetch: jest.fn() },
    });

    expect(screen.getByRole("status")).toHaveTextContent("Loading rule-break counts…");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(cells("repair")[1]).toHaveTextContent("Loading…");
    expect(cells("repair")[1]).toHaveAttribute("aria-busy", "true");
    expect(cells("repair")[1]).not.toHaveTextContent("—");
    expect(within(cells("repair")[1]).queryByRole("link")).toBeNull();
  });

  it("still lists every agent when only the outcomes fail, so the editor stays one click away", async () => {
    const stats = failed();
    renderIndex({ stats });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Run outcomes did not load, so the table cannot rank agents yet",
    );
    expect(bodyRows()).toHaveLength(5);
    // A missing count is a dash, never a plausible zero or "never".
    expect(screen.queryByText("never")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(stats.refetch).toHaveBeenCalled();
  });

  it("marks an agent that never ran as never, beside its em dash", () => {
    renderIndex();

    expect(cells("blog_post")[5]).toHaveTextContent("never");
  });

  it("filters, and offers the way back when nothing matches", async () => {
    renderIndex();

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter agents" }), "zzz");
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show every agent" }));
    expect(bodyRows()).toHaveLength(5);
  });
});

describe("the keyboard and the one action control", () => {
  it("opens New agent… from its button and says whether the dialog is open", async () => {
    const props = renderIndex();
    const button = screen.getByRole("button", { name: "New agent…" });

    expect(button).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(button);
    expect(props.onNewAgent).toHaveBeenCalledTimes(1);
  });

  it("reports the dialog as expanded while it is open", () => {
    renderIndex({ newAgentOpen: true });

    expect(screen.getByRole("button", { name: "New agent…" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("follows a Rule breaks link to the Rules tab from the keyboard", async () => {
    const user = userEvent.setup();
    renderIndex();
    const link = within(cells("blog_post")[1]).getByRole("link");
    link.focus();
    expect(link).toHaveFocus();
    expect(link).toHaveAttribute("href", "/studio/agents/blog_post?tab=rules");
    await user.keyboard("{Enter}");
  });

  it("puts every sort control on a real button inside its header cell", () => {
    // The surface is read-only, so nothing is disabled and nothing needs a
    // double-submit guard; what it does need is to be reachable by tab.
    renderIndex();

    for (const header of within(table()).getAllByRole("columnheader")) {
      for (const control of header.querySelectorAll("button")) {
        expect(control).not.toBeDisabled();
        expect(control.textContent?.trim()).not.toBe("");
      }
    }
  });

  it("stays one unfiltered table with nothing hidden by default", () => {
    // 34 agents live, under the repo's 50-row threshold, and the search box
    // already covers it.
    renderIndex();

    expect(within(table()).getAllByRole("row")).toHaveLength(AGENTS.length + 1);
  });

  it("keeps sort labels on one line so Last run cannot squeeze at 1024px", () => {
    const css = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "../StudioIndex.css"),
      "utf8",
    );
    expect(css).toMatch(/\.studio-index-sort\s*\{[^}]*white-space:\s*nowrap/);
    expect(css).toMatch(/\.studio-index-sort\s*\{[^}]*overflow:\s*hidden/);
    expect(css).toMatch(/\.studio-index-sort\s*\{[^}]*text-overflow:\s*ellipsis/);
  });

  it("keeps Mostly and Fails most at wide enough that a rung name does not break mid-word", () => {
    const css = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "../AgentIndex.css"),
      "utf8",
    );
    expect(css).toMatch(/\.agent-index-category\s*\{[^}]*min-width:\s*6\.5rem/);
    expect(css).toMatch(/\.agent-index-category\s*\{[^}]*overflow-wrap:\s*break-word/);
  });
});
