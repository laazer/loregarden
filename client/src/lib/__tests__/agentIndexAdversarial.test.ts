/**
 * Adversarial cover for the index rows (lg-verdict-outcome-137, U2-U3).
 *
 * The inherited suite pins the decision — rank and alert on the credible lower
 * bound, never the mean — with the live figures that decision was made on. What
 * it does not pin is the *edges* of the rule it chose:
 *
 * - **the rounding boundary.** `isFailureAlert` compares on the PRINTED percent,
 *   on purpose, and its own comment says why. The inherited tests sit at 14.9%
 *   (flagged) and 10.9% (not), which leaves the whole band between 14.5 and 15
 *   untested — exactly where "compared on the printed percent" differs from
 *   "compared on the ratio". A comparison moved back to the raw ratio passes
 *   every inherited test and silently stops flagging ticket_scoper.
 * - **order.** The server sends rows in whatever order its grouped scan
 *   produced, and the module documents a tie-break ("ties go to the agent with
 *   more runs, then by name"). Nothing asserts the sort is stable, or that two
 *   agents sharing a lower bound land in a defined order, so a re-render can
 *   reshuffle rows under the operator's cursor.
 * - **nulls.** Two agents have no bound at all (nothing graded) and two have no
 *   runs. Nothing pins where they go when the direction flips, and an interleave
 *   puts an ungraded agent above a 45% one.
 * - **a partial row.** The client "renders server fields and rounds for
 *   display", so a row the server sent half of — a rate with no interval, from
 *   a build mid-deploy — must not become `NaN%` on screen.
 */

import type { AgentRunStats, StudioAgent } from "../../api/types";
import {
  FAILURE_RATE_ALERT,
  agentIndexRows,
  isFailureAlert,
  matchesAgentFilter,
  ratePercent,
  sortAgentRows,
  type AgentIndexRow,
} from "../agentIndex";

function agent(slug: string, extra: Partial<StudioAgent> = {}): StudioAgent {
  return { slug, name: slug, description: "", built_in: true, ...extra } as StudioAgent;
}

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

/** A graded agent at an exact lower bound, with the rest of the row consistent. */
function atBound(agent_id: string, lower: number, runs = 200): AgentRunStats {
  return stat(agent_id, {
    runs,
    not_clean: Math.round(lower * runs),
    observed_rate: lower + 0.03,
    lower_bound: lower,
    upper_bound: Math.min(1, lower + 0.06),
    dominant_rung: "rerouted",
    dominant_rung_count: Math.round(lower * runs),
  });
}

const names = (rows: readonly AgentIndexRow[]) => rows.map((row) => row.agent.slug);
const only = (slug: string, row: AgentRunStats) => agentIndexRows([agent(slug)], [row])[0];

describe("the printed-percent boundary the alert is compared on", () => {
  // The threshold prints as 15%. A bound that prints 15% is flagged; one that
  // prints 14% is not. Both sides of the rounding step, and the step itself.
  it.each([
    [0.1451, true, "14.51% prints as 15%"],
    [0.1499, true, "14.99% prints as 15%"],
    [FAILURE_RATE_ALERT, true, "the threshold itself"],
    [0.1449, false, "14.49% prints as 14%"],
    [0.1401, false, "14.01% prints as 14%"],
  ])("flags %p: %p (%s)", (lower, expected) => {
    expect(isFailureAlert(only("a", atBound("a", lower)))).toBe(expected);
  });

  it("reads the lower bound and never the rate or the upper bound", () => {
    // A row whose rate and upper bound are far above the threshold and whose
    // credible lower bound is not. Comparing either of the other two flags it.
    const row = only(
      "thin",
      stat("thin", {
        runs: 5,
        not_clean: 3,
        observed_rate: 0.6,
        lower_bound: 0.1,
        upper_bound: 0.90561,
      }),
    );

    expect(ratePercent(row.rate!)).toBeGreaterThan(ratePercent(FAILURE_RATE_ALERT));
    expect(isFailureAlert(row)).toBe(false);
  });

  it("flags nothing on a row the server sent no lower bound for", () => {
    // Half a row: a rate with no interval. There is no bound to compare, and a
    // `?? 0` or a `?? row.rate` fallback is a guess presented as a measurement.
    const row = only("half", stat("half", { runs: 40, not_clean: 20, observed_rate: 0.5 }));

    expect(row.lowerBound).toBeNull();
    expect(isFailureAlert(row)).toBe(false);
  });

  it("prints a whole number for every rate in range, and never NaN", () => {
    for (let step = 0; step <= 100; step += 1) {
      const percent = ratePercent(step / 100);

      expect(Number.isInteger(percent)).toBe(true);
      expect(percent).toBeGreaterThanOrEqual(0);
      expect(percent).toBeLessThanOrEqual(100);
    }
  });
});

describe("the order the table opens in", () => {
  const ROWS: AgentRunStats[] = [
    atBound("repair", 0.39338, 296),
    atBound("scoper", 0.148956, 347),
    stat("thin", { runs: 1, not_clean: 0, observed_rate: 0, lower_bound: 0.000386, upper_bound: 0.853254 }),
    stat("nothing_graded", { runs: 9, graded: 0 }),
    stat("never_ran", { runs: 0, graded: 0, last_run_at: null }),
  ];
  const AGENTS = ROWS.map((row) => agent(row.agent_id));

  it("sorts the same however the server happened to order its rows", () => {
    // One grouped scan's row order is not a contract, and a sort that fell back
    // on input order for ties re-ranks the table on every refetch.
    const forward = names(sortAgentRows(agentIndexRows(AGENTS, ROWS), "rate", "descending"));
    const backward = names(
      sortAgentRows(agentIndexRows([...AGENTS].reverse(), [...ROWS].reverse()), "rate", "descending"),
    );

    expect(backward).toEqual(forward);
  });

  it("is stable when sorted twice", () => {
    const once = sortAgentRows(agentIndexRows(AGENTS, ROWS), "rate", "descending");

    expect(names(sortAgentRows(once, "rate", "descending"))).toEqual(names(once));
  });

  it("breaks a tied lower bound on runs and then on name, as it documents", () => {
    // Two agents at the same bound and a third at the same bound and the same
    // run count. Without a documented tie-break the three are in engine order.
    const tied = [atBound("zeta", 0.2, 50), atBound("alpha", 0.2, 50), atBound("busy", 0.2, 500)];
    const rows = sortAgentRows(
      agentIndexRows(tied.map((row) => agent(row.agent_id)), tied),
      "rate",
      "descending",
    );

    expect(names(rows)).toEqual(["busy", "alpha", "zeta"]);
  });

  it("ignores the upper bound when the lower bounds tie", () => {
    // A wide interval is less evidence, not a worse agent. Ranking on the width
    // would put a one-run agent above a measured one.
    const wide = stat("wide", { runs: 4, not_clean: 1, observed_rate: 0.25, lower_bound: 0.2, upper_bound: 0.95 });
    const narrow = stat("narrow", { runs: 400, not_clean: 100, observed_rate: 0.25, lower_bound: 0.2, upper_bound: 0.3 });
    const rows = sortAgentRows(
      agentIndexRows([agent("wide"), agent("narrow")], [wide, narrow]),
      "rate",
      "descending",
    );

    expect(names(rows)).toEqual(["narrow", "wide"]);
  });

  it.each(["descending", "ascending"] as const)(
    "keeps the un-ranked agents together at one end when sorting %s",
    (direction) => {
      // Never interleaved: an agent with nothing graded has no position among
      // the ranked ones, and putting it between 45% and 15% says it does.
      const rows = sortAgentRows(agentIndexRows(AGENTS, ROWS), "rate", direction);
      const ranked = rows.map((row) => row.lowerBound !== null);
      const firstUnranked = ranked.indexOf(false);

      expect(firstUnranked).toBeGreaterThanOrEqual(0);
      expect(ranked.slice(firstUnranked)).not.toContain(true);
    },
  );
});

describe("rows the server could send that the table must survive", () => {
  it("gives one row per agent even when a stat row arrives twice", () => {
    const rows = agentIndexRows([agent("repair")], [atBound("repair", 0.3), atBound("repair", 0.3)]);

    expect(rows).toHaveLength(1);
    expect(rows[0].lowerBound).toBe(0.3);
  });

  it("leaves out a stats row for an agent that no longer exists", () => {
    // The two reads are separate requests; a deleted agent can be in one and
    // not the other, and inventing a row for it links to a 404.
    const rows = agentIndexRows([agent("repair")], [atBound("repair", 0.3), atBound("deleted", 0.9)]);

    expect(names(rows)).toEqual(["repair"]);
  });

  it("carries no NaN onto any row, from any partial server payload", () => {
    const partials: AgentRunStats[] = [
      stat("no_interval", { runs: 10, not_clean: 5, observed_rate: 0.5 }),
      stat("no_rate", { runs: 10, graded: 0, lower_bound: null, upper_bound: null }),
      stat("no_runs", { runs: 0, graded: 0, last_run_at: null }),
    ];

    for (const row of agentIndexRows(partials.map((p) => agent(p.agent_id)), partials)) {
      for (const value of Object.values(row)) {
        if (typeof value === "number") expect(Number.isFinite(value)).toBe(true);
      }
      expect(JSON.stringify(row)).not.toMatch(/NaN|Infinity/);
      expect(() => isFailureAlert(row)).not.toThrow();
      expect(matchesAgentFilter(row, "")).toBe(true);
    }
  });
});
