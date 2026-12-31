/**
 * Rules-tab row helpers: sort, filter, and the broken-count button name.
 * Display only — matching past runs stays on the server.
 */

import type { AgentRuleRow, AgentRulesPayload } from "../../api/studioTypes";
import type { SortDirection } from "../../lib/indexSort";

export const RULES_PAGE = 50;

export type RulesSortKey = "rule" | "broken";

export function isUnmeasured(row: AgentRuleRow): boolean {
  return row.broken_label === "Not measured";
}

export function brokenCountOf(row: AgentRuleRow): number {
  if (typeof row.broken_count === "number") return row.broken_count;
  const match = /^(\d+) of /.exec(row.broken_label);
  return match ? Number(match[1]) : 0;
}

export function breaksButtonName(count: number): string {
  return `Show the ${count} ${count === 1 ? "run" : "runs"} that broke this rule`;
}

/** Where a rule does not hold, as its button says it. */
export function gapLabel(adapter: string): string {
  if (adapter === "chat") return "Does not hold in chat";
  return `Does not hold on ${adapter.charAt(0).toUpperCase()}${adapter.slice(1)}`;
}

export function matchesRuleFilter(row: AgentRuleRow, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return row.text.toLowerCase().includes(needle);
}

/** The rules with one just saved, while its past runs are counted again. */
export function withSavedRule(rules: AgentRulesPayload, saved: AgentRuleRow): AgentRulesPayload {
  // A check that is off has no runs to count.
  const row = saved.check?.enabled ? { ...saved, broken_label: "Counting…", broken_count: 0 } : saved;
  const shared = Boolean(saved.check?.enabled && saved.check.every_agent);
  const inEvery = rules.every_agent_rules.some((rule) => rule.id === saved.id);
  const placed = (rows: AgentRuleRow[], here: boolean) => {
    if (!here) return rows.filter((rule) => rule.id !== saved.id);
    return rows.some((rule) => rule.id === saved.id) ? rows.map((rule) => (rule.id === saved.id ? row : rule)) : [...rows, row];
  };
  // Only a rule of this agent's own moves; the refetch settles one that stops being shared.
  const every = shared || inEvery;
  return { ...rules, own_rules: placed(rules.own_rules, !every), every_agent_rules: placed(rules.every_agent_rules, every) };
}

/** Broken descending, Not measured last, ties by rule text. */
export function sortRuleRows(
  rows: readonly AgentRuleRow[],
  key: RulesSortKey,
  direction: SortDirection,
): AgentRuleRow[] {
  const sign = direction === "ascending" ? 1 : -1;
  return [...rows].sort((a, b) => {
    if (key === "broken") {
      const aLast = isUnmeasured(a) ? 1 : 0;
      const bLast = isUnmeasured(b) ? 1 : 0;
      if (aLast !== bLast) return aLast - bLast;
      const byCount = sign * (brokenCountOf(a) - brokenCountOf(b));
      if (byCount) return byCount;
    } else {
      const byText = sign * a.text.localeCompare(b.text);
      if (byText) return byText;
    }
    return a.text.localeCompare(b.text);
  });
}
