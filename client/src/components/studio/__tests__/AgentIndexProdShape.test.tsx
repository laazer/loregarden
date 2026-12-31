/**
 * The Agents index at production volume (lg-verdict-outcome-137, U4).
 *
 * Rendered over the API's own responses on the production-shaped scenario
 * (`server/tests/test_prod_shape_fixtures.py` records them), not over
 * hand-written rows: a table of four fixtures cannot show a column that prints
 * the same label on every row, and `passed_after_autofix` is 0.2% of graded
 * outcomes live, so three per-rung columns would have done exactly that.
 *
 * Measured live, read-only, 2026-12-06: 34 agents, 30 with runs, 7,334 finished
 * runs, 28 agents at 10+ finished runs, 2 at exactly 1. The scenario creates no
 * studio `Agent` rows today, so `testing/prod_shape.py` grows them as part of
 * this ticket — a scenario that disagrees with production is worse than none.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { AgentRunStats, StudioAgent } from "../../../api/types";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { AgentIndex } from "../AgentIndex";
import agentsFixture from "../../../test/fixtures/prod-shape/studio-agents.json";
import statsFixture from "../../../test/fixtures/prod-shape/studio-agent-run-stats.json";

const AGENTS = agentsFixture as unknown as StudioAgent[];
const STATS = statsFixture as unknown as AgentRunStats[];

function ok<T>(data: T) {
  return { data, isPending: false, isError: false, isFetching: false, error: null, refetch: jest.fn() };
}

function renderIndex() {
  // Spread a variable: AgentIndex's Props omit ruleBreaks until implement, and a
  // JSX attribute literal would fail tsc on that extra key.
  const props = {
    agents: ok(AGENTS),
    stats: ok(STATS),
    ruleBreaks: ok({
      breaks: Object.fromEntries(AGENTS.map((agent) => [agent.slug, 0])),
      unmeasured_runs: 0,
    }),
    onNewAgent: jest.fn(),
    newAgentOpen: false as const,
  };
  return render(
    <MemoryRouter>
      <AgentIndex {...props} />
    </MemoryRouter>,
  );
}

describe("the scenario the index is rendered over", () => {
  it("holds enough agents to be the table's real shape", () => {
    expect(AGENTS.length).toBeGreaterThanOrEqual(20);
    expect(STATS.filter((row) => row.runs > 0).length).toBeGreaterThanOrEqual(15);
  });

  it("holds an agent whose finished runs are not all graded", () => {
    // The ungraded population is 8% of live rows; a scenario with none of it
    // cannot show the muted count or the "not graded yet" rate.
    expect(STATS.some((row) => row.ungraded > 0)).toBe(true);
  });

  it("holds an agent under three finished runs", () => {
    // Two agents live sit at exactly one finished run. They are the case the
    // deleted MIN_RUNS_FOR_RATE fade existed for, and the case the interval's
    // 85pp width now answers instead.
    expect(STATS.some((row) => row.runs > 0 && row.runs < 3)).toBe(true);
  });

  it("holds more than one distinct dominant rung, so the column is not one label", () => {
    const rungs = new Set(STATS.map((row) => row.dominant_rung).filter(Boolean));

    expect(rungs.size).toBeGreaterThan(1);
  });
});

describe("the index at production volume", () => {
  it("reports no usability problem", () => {
    const { container } = renderIndex();

    expect(findUsabilityProblems(container)).toEqual([]);
  });

  it("control: a per-rung breakdown repeated on every row is flagged", () => {
    // Without a control, a pass would only prove the checker is blind here.
    //
    // Note on the criterion's wording: `findUsabilityProblems` reports
    // `repeated-text` only for elements of 20 characters or more, so three bare
    // `<td>0</td>` columns are NOT what it flags — the rejected design's real
    // cost is a labelled breakdown that reads the same on nearly every row,
    // which is what this control renders. The design decision is unchanged;
    // the mechanism named for it in the criterion is not what fires.
    const { container } = render(
      <table>
        <thead>
          <tr>
            <th scope="col">Agent</th>
            <th scope="col">Outcome breakdown</th>
          </tr>
        </thead>
        <tbody>
          {STATS.map((row) => (
            <tr key={row.agent_id}>
              <th scope="row">
                <a href={`/studio/agents/${row.agent_id}`}>{row.agent_id}</a>
              </th>
              <td>passed after autofix: 0 · rerouted: 0 · blocked: 0</td>
            </tr>
          ))}
        </tbody>
      </table>,
    );

    expect(findUsabilityProblems(container).map((problem) => problem.kind)).toEqual(
      expect.arrayContaining(["repeated-text"]),
    );
  });

  it("gives every row one primary action: the agent name opens its editor", () => {
    renderIndex();
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);

    expect(rows).toHaveLength(AGENTS.length);
    for (const row of rows) {
      expect(within(row).getByRole("rowheader").querySelector("a")).toHaveAttribute("href");
    }
  });

  it("stays one table, filterable in place, with no new navigation", async () => {
    renderIndex();
    const before = within(screen.getByRole("table")).getAllByRole("row").length;

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter agents" }), AGENTS[0].slug);

    expect(within(screen.getByRole("table")).getAllByRole("row").length).toBeLessThan(before);
  });

  it("prints a credible interval on every agent that has a rate", () => {
    renderIndex();
    const rated = STATS.filter((row) => row.observed_rate !== null);
    expect(rated.length).toBeGreaterThan(0);

    const text = screen.getByRole("table").textContent ?? "";
    const intervals = text.match(/\d+\s*[–-]\s*\d+\s*%/g) ?? [];

    expect(intervals.length).toBe(rated.length);
  });
});
