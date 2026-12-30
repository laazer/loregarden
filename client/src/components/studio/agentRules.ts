/**
 * Rules-tab row helpers: sort, filter, and the broken-count button name.
 * Display only — matching past runs stays on the server.
 */

import type {
  AgentRuleCheck,
  AgentRuleRow,
  AgentRulesPayload,
  AgentRuleTried,
  RuleBreakAction,
  RuleCheckKind,
} from "../../api/studioTypes";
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

/** What a check of each kind keeps an agent to, before the names it lists. */
export const PATTERNS_LABEL: Record<RuleCheckKind, string> = {
  files: "May not change",
  commands: "May not run",
  required_tool: "Must use",
};

export const ACTION_LABEL: Record<RuleBreakAction, string> = {
  send_back: "Send it back to the agent",
  refuse: "Refuse the command",
  ask: "Ask me",
  record: "Only record it",
};

export function blocksLabel(check: Pick<AgentRuleCheck, "kind" | "patterns" | "exceptions">): string {
  const except = check.exceptions.length ? ` except ${check.exceptions.join(", ")}` : "";
  return `${PATTERNS_LABEL[check.kind]} ${check.patterns.join(", ")}${except}`;
}

export function namesLabel(names: readonly string[]): string {
  if (names.length > 3) return `${names[0]}, ${names[1]} and ${names.length - 2} more`;
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : (names[0] ?? "");
}

/** As the server compares two rules: spacing and case aside, the same words. */
export function sameRuleText(a: string, b: string): boolean {
  const plain = (text: string) => text.trim().split(/\s+/).join(" ").toLowerCase();
  return plain(a) === plain(b);
}

/** Whether a rule answers a search: by its words, who has it, or what its check names. */
export function matchesChoice(
  rule: { text: string; agents?: readonly string[]; check?: Pick<AgentRuleCheck, "patterns"> | null },
  query: string,
): boolean {
  const plain = (text: string) => text.toLowerCase().replaceAll("`", "");
  const all = plain([rule.text, ...(rule.agents ?? []), ...(rule.check?.patterns ?? [])].join(" "));
  return plain(query).split(/\s+/).every((word) => all.includes(word));
}

/** How a check did on past runs. Runs that left no record are not runs it passed. */
export function triedLabel({ runs, measured_count, ended_count, read_count }: AgentRuleTried): string {
  if (!ended_count) return "Not measured: no run has ended yet";
  if (!measured_count) return "Not measured: no past run left a record of this";
  const newest = read_count < ended_count ? "newest " : "";
  const caught = runs.length ? `Would have caught ${runs.length}` : "Would have caught none";
  return `${caught} of the ${newest}${measured_count.toLocaleString()} ${measured_count === 1 ? "run" : "runs"}`;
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
