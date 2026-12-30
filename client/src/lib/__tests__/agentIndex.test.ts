/**
 * Agent Studio's index rows: the observed-outcome posterior, and the end of
 * client-side damping (lg-verdict-outcome-137, U3).
 *
 * The step function this replaces had a cliff at ten runs: nine runs were
 * faded and ranked last, ten were ranked and alerted on. The server now sends
 * a 95% credible interval, and the interval's width *is* the damping — 85pp
 * for a one-run agent. Ranking and the alert read the credible LOWER bound,
 * compared on the printed whole percent, never the posterior mean.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";

import type { AgentRunStats, StudioAgent } from "../../api/types";
import * as agentIndexModule from "../agentIndex";
import {
  FAILURE_RATE_ALERT,
  agentIndexRows,
  isFailureAlert,
  matchesAgentFilter,
  ratePercent,
  sortAgentRows,
} from "../agentIndex";

function agent(slug: string, extra: Partial<StudioAgent> = {}): StudioAgent {
  return { slug, name: slug, description: "", built_in: true, ...extra } as StudioAgent;
}

/** One row as the server computes it: exact Beta quantiles over graded runs. */
function stat(
  agent_id: string,
  fields: Partial<AgentRunStats> & { runs: number },
): AgentRunStats {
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

const names = (rows: readonly agentIndexModule.AgentIndexRow[]) =>
  rows.map((row) => row.agent.slug);

/** The live figures the ranking decision was made on; each is an exact posterior. */
const REPAIR = stat("repair", {
  runs: 296,
  not_clean: 133,
  observed_rate: 133 / 296,
  lower_bound: 0.39338,
  upper_bound: 0.506255,
  dominant_rung: "rerouted",
  dominant_rung_count: 90,
});
const SCOPER = stat("ticket_scoper", {
  runs: 347,
  graded: 347,
  not_clean: 65,
  observed_rate: 65 / 347,
  lower_bound: 0.148956,
  upper_bound: 0.230873,
  dominant_rung: "blocked",
  dominant_rung_count: 40,
});
/** 3 not-clean of 5 graded: a 60% raw rate on a 21-91% interval. */
const LOUD = stat("sprite_artist", {
  runs: 5,
  not_clean: 3,
  observed_rate: 0.6,
  lower_bound: 0.209417,
  upper_bound: 0.90561,
  dominant_rung: "rerouted",
  dominant_rung_count: 2,
});
/** 0 not-clean of 1 graded: mean 25%, lower bound ~0%, upper bound 85.3%. */
const THIN = stat("python_reviewer", {
  runs: 1,
  not_clean: 0,
  observed_rate: 0,
  lower_bound: 0.000386,
  upper_bound: 0.853254,
});

describe("agentIndex rows", () => {
  it("joins the posterior by slug, and leaves an agent that never ran with no rate", () => {
    const rows = agentIndexRows([agent("repair"), agent("blog_post")], [REPAIR]);
    const [repair, blog] = rows;

    expect(repair).toMatchObject({
      runs: 296,
      graded: 296,
      ungraded: 0,
      notClean: 133,
      lowerBound: 0.39338,
      upperBound: 0.506255,
      dominantRung: { rung: "rerouted", count: 90 },
    });
    expect(repair.rate).toBeCloseTo(133 / 296);
    expect(blog).toMatchObject({ runs: 0, graded: 0, ungraded: 0, rate: null, lastRunAt: null });
    expect(blog.lowerBound).toBeNull();
  });

  it("keeps the ungraded count apart from the graded denominator", () => {
    // 10 clean and 10 ungraded: the rate is over 10 runs, not 20.
    const [row] = agentIndexRows(
      [agent("planner")],
      [stat("planner", { runs: 20, graded: 10, not_clean: 0, observed_rate: 0, lower_bound: 0.0025, upper_bound: 0.2588 })],
    );

    expect([row.runs, row.graded, row.ungraded]).toEqual([20, 10, 10]);
  });

  it("distinguishes 'nothing graded' from a measured zero", () => {
    const [none] = agentIndexRows([agent("a")], [stat("a", { runs: 6, graded: 0 })]);
    const [zero] = agentIndexRows(
      [agent("b")],
      [stat("b", { runs: 6, not_clean: 0, observed_rate: 0, lower_bound: 0.0001, upper_bound: 0.39 })],
    );

    expect(none.rate).toBeNull();
    expect(zero.rate).toBe(0);
  });
});

describe("agentIndex ranking and the alert", () => {
  it("ranks on the credible lower bound, so one bad run never tops the table", () => {
    const rows = sortAgentRows(
      agentIndexRows([agent("repair"), agent("ticket_scoper"), agent("python_reviewer"), agent("blog_post")], [
        REPAIR,
        SCOPER,
        THIN,
      ]),
      "rate",
      "descending",
    );

    expect(names(rows)).toEqual(["repair", "ticket_scoper", "python_reviewer", "blog_post"]);
  });

  it("never ranks on the observed rate, which a thin sample can shout", () => {
    // sprite_artist is 3 of 5: a 60% rate, above repair's 45%, on evidence a
    // fifth as thick. Ranking on the rate puts it top; its credible lower
    // bound (21% against repair's 39%) puts it second, which is the whole
    // reason the ranking reads the bound.
    const rows = sortAgentRows(
      agentIndexRows([agent("sprite_artist"), agent("repair")], [LOUD, REPAIR]),
      "rate",
      "descending",
    );

    expect(names(rows)).toEqual(["repair", "sprite_artist"]);
  });

  it("never ranks a single clean run above a measured one", () => {
    // THIN's posterior mean is 25%, above ticket_scoper's 17%. Its lower bound
    // is ~0%, so it ranks last.
    const rows = sortAgentRows(
      agentIndexRows([agent("python_reviewer"), agent("ticket_scoper")], [THIN, SCOPER]),
      "rate",
      "descending",
    );

    expect(names(rows)).toEqual(["ticket_scoper", "python_reviewer"]);
  });

  it("does not flag an agent with no not-clean run out of one, though its mean is 25%", () => {
    const [row] = agentIndexRows([agent("python_reviewer")], [THIN]);

    expect(row.lowerBound! * 100).toBeLessThan(1);
    expect(isFailureAlert(row)).toBe(false);
  });

  it("flags a lower bound of 14.9% because it prints as 15%", () => {
    // The rule already documented on isFailureAlert: compared on the printed
    // percent, because a "15%" left unflagged under a 15% rule reads as a bug.
    const [row] = agentIndexRows([agent("ticket_scoper")], [SCOPER]);

    expect(ratePercent(row.lowerBound!)).toBe(ratePercent(FAILURE_RATE_ALERT));
    expect(isFailureAlert(row)).toBe(true);
  });

  it("does not flag a lower bound that prints below the threshold", () => {
    const [row] = agentIndexRows(
      [agent("frontend_implementer")],
      [stat("frontend_implementer", { runs: 233, not_clean: 35, observed_rate: 35 / 233, lower_bound: 0.1094, upper_bound: 0.2004 })],
    );

    expect(isFailureAlert(row)).toBe(false);
  });

  it("flags nothing when nothing is graded", () => {
    const [row] = agentIndexRows([agent("gatekeeper")], [stat("gatekeeper", { runs: 9, graded: 0 })]);

    expect(isFailureAlert(row)).toBe(false);
  });

  it("sorts by name, by runs, and by the rule-break count", () => {
    const rows = agentIndexRows(
      [agent("b"), agent("a"), agent("c")],
      [stat("b", { runs: 5, not_clean: 1 }), stat("c", { runs: 9, not_clean: 4 })],
      { b: 1, c: 4 },
    );

    expect(names(sortAgentRows(rows, "name", "ascending"))).toEqual(["a", "b", "c"]);
    expect(names(sortAgentRows(rows, "runs", "descending"))).toEqual(["c", "b", "a"]);
    expect(names(sortAgentRows(rows, "ruleBreaks", "descending"))).toEqual(["c", "b", "a"]);
  });

  it("filters on name, slug and description", () => {
    const [row] = agentIndexRows([agent("repair", { name: "Repair", description: "Fixes gates" })], []);

    expect(matchesAgentFilter(row, "gates")).toBe(true);
    expect(matchesAgentFilter(row, "  REP ")).toBe(true);
    expect(matchesAgentFilter(row, "planner")).toBe(false);
  });
});

describe("the end of client-side damping", () => {
  it("exports no run threshold and no reliability flag", () => {
    // Two dampings in series drift, and the drift surfaces as an agent the
    // server calls unproven that the table ranks first.
    expect(agentIndexModule).not.toHaveProperty("MIN_RUNS_FOR_RATE");
    expect(agentIndexModule).not.toHaveProperty("rateReliable");
  });

  it("names no run threshold anywhere in its source, docstring included", () => {
    const source = readFileSync(join(__dirname, "..", "agentIndex.ts"), "utf8");

    expect(source).not.toMatch(/MIN_RUNS_FOR_RATE|rateReliable/);
  });

  it("puts no reliability flag on a row", () => {
    const [row] = agentIndexRows([agent("repair")], [REPAIR]);

    expect(row).not.toHaveProperty("rateReliable");
  });
});

describe("where the posterior fields are declared", () => {
  const read = (file: string) =>
    readFileSync(join(__dirname, "..", "..", "api", file), "utf8");
  const POSTERIOR = ["observed_rate", "lower_bound", "upper_bound", "dominant_rung"];

  it("declares them in studioTypes.ts beside AgentRunStats", () => {
    const source = read("studioTypes.ts");

    for (const field of POSTERIOR) expect(source).toContain(field);
  });

  it("leaves types.ts alone, which is already over the 1200-line cap", () => {
    // lg-verdict-outcome-1652 is wont_do, and types.ts re-exports studioTypes.
    const source = read("types.ts");

    for (const field of POSTERIOR) expect(source).not.toContain(field);
  });
});
