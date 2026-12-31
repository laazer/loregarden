/**
 * Agent Studio's index: every agent with how its runs have gone, ranked so the
 * one whose prompt most needs reading is on top.
 *
 * The server observes four outcome rungs on each finished run and sends a Beta
 * posterior over the three that are not a clean pass: a rate, and a 95% credible
 * interval around it. This module joins that by slug, ranks on the interval's
 * LOWER bound, and does no damping of its own — the interval's width is the
 * damping, and it is 85 percentage points wide for an agent with one run. Two
 * dampings in series drift, and the drift surfaces as an agent the server calls
 * unproven that the table ranks first.
 *
 * So there is one threshold left, `FAILURE_RATE_ALERT`, and it is about not
 * crying wolf: a rate is marked as a problem only once its credible lower bound
 * reaches it, so the colour lands on the few agents that need it.
 */

import type { AgentRunStats, ObservedOutcomeRung, StudioAgent } from "../api/types";
import type { SortDirection } from "./indexSort";

export const FAILURE_RATE_ALERT = 0.15;

export interface AgentIndexRow {
  agent: StudioAgent;
  runs: number;
  /** Of `runs`, those carrying an observed rung: the posterior's denominator. */
  graded: number;
  /** Of `runs`, those with no rung yet. Never in the denominator. */
  ungraded: number;
  /** Graded runs on a rung other than a clean pass. */
  notClean: number;
  /** Observed not-clean rate over graded runs; null when nothing is graded. */
  rate: number | null;
  /** The posterior's 2.5th percentile; null when nothing is graded. */
  lowerBound: number | null;
  /** The posterior's 97.5th percentile; null when nothing is graded. */
  upperBound: number | null;
  /** The most frequent non-clean rung and its count; null with no such run. */
  dominantRung: { rung: ObservedOutcomeRung; count: number } | null;
  lastRunAt: string | null;
  /** Where it fails most, and how often; null with no failure. */
  worstStage: { stage: string; failed: number } | null;
  /** Unstopped rule breaks; 0 when none, including a never-run agent; null when its runs are not measured. */
  ruleBreaks: number | null;
}

export type AgentSortKey = "name" | "runs" | "ruleBreaks" | "rate" | "worst" | "lastRun";

export function agentIndexRows(
  agents: readonly StudioAgent[],
  stats: readonly AgentRunStats[],
  ruleBreaks: Readonly<Record<string, number | null>> = {},
): AgentIndexRow[] {
  const byId = new Map(stats.map((row) => [row.agent_id, row]));
  return agents.map((agent) => {
    const row = byId.get(agent.slug);
    return {
      agent,
      runs: row?.runs ?? 0,
      graded: row?.graded ?? 0,
      ungraded: row?.ungraded ?? 0,
      notClean: row?.not_clean ?? 0,
      ruleBreaks: agent.slug in ruleBreaks ? ruleBreaks[agent.slug] : 0,
      rate: row?.observed_rate ?? null,
      lowerBound: row?.lower_bound ?? null,
      upperBound: row?.upper_bound ?? null,
      dominantRung:
        row?.dominant_rung != null && row.dominant_rung_count > 0
          ? { rung: row.dominant_rung, count: row.dominant_rung_count }
          : null,
      lastRunAt: row?.last_run_at ?? null,
      worstStage:
        row?.worst_stage != null && row.worst_stage_failed > 0
          ? { stage: row.worst_stage, failed: row.worst_stage_failed }
          : null,
    };
  });
}

/** Whole percent, as the table prints it. */
export function ratePercent(rate: number): number {
  return Math.round(rate * 100);
}

/**
 * Compared on the printed percent, not the raw ratio: a bound of 14.9% prints
 * as "15%", and a "15%" left unflagged under a 15% rule reads as a bug.
 *
 * Read off the credible lower bound and never the rate: an agent whose single
 * run was clean has a posterior mean of 25% and a lower bound of ~0%, and
 * flagging it is the crying-wolf this threshold exists to avoid.
 */
export function isFailureAlert(row: AgentIndexRow): boolean {
  return (
    row.lowerBound !== null && ratePercent(row.lowerBound) >= ratePercent(FAILURE_RATE_ALERT)
  );
}

/**
 * Whether a row has no place in the rate ranking at all. An agent with nothing
 * graded is not better or worse than a measured one, so it goes to the end of
 * the table whichever way the column is sorted rather than being interleaved.
 */
function unranked(row: AgentIndexRow): number {
  return row.lowerBound === null ? 1 : 0;
}

const COMPARE: Record<AgentSortKey, (a: AgentIndexRow, b: AgentIndexRow) => number> = {
  name: (a, b) => a.agent.name.localeCompare(b.agent.name),
  runs: (a, b) => a.runs - b.runs,
  ruleBreaks: (a, b) => (a.ruleBreaks ?? -1) - (b.ruleBreaks ?? -1),
  // The credible lower bound, never the mean and never the interval's width: a
  // wide interval is less evidence, not a worse agent.
  rate: (a, b) => (a.lowerBound ?? 0) - (b.lowerBound ?? 0),
  // By how often it failed there, so the worst single hotspot ranks first.
  worst: (a, b) => (a.worstStage?.failed ?? 0) - (b.worstStage?.failed ?? 0),
  lastRun: (a, b) => (a.lastRunAt ?? "").localeCompare(b.lastRunAt ?? ""),
};

/** Keys whose un-ranked rows sit at the end in both directions. */
const RANKED_LAST: Partial<Record<AgentSortKey, true>> = { rate: true };

/** Sorted by `key`; ties go to the agent with more runs, then by name. */
export function sortAgentRows(
  rows: readonly AgentIndexRow[],
  key: AgentSortKey,
  direction: SortDirection,
): AgentIndexRow[] {
  const sign = direction === "ascending" ? 1 : -1;
  const last = RANKED_LAST[key] ? unranked : () => 0;
  return [...rows].sort(
    (a, b) =>
      last(a) - last(b) ||
      sign * COMPARE[key](a, b) ||
      b.runs - a.runs ||
      a.agent.name.localeCompare(b.agent.name),
  );
}

export function matchesAgentFilter(row: AgentIndexRow, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return [row.agent.name, row.agent.slug, row.agent.description].some((text) =>
    text.toLowerCase().includes(needle),
  );
}
