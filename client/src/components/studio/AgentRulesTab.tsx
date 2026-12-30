/**
 * A saved agent's Rules tab: which rules it has, what stops each one, and how
 * often measured runs broke it. Two tables — this agent's rules, and the rules
 * every agent has — with a dialog over a positive broken count.
 */

import { useMemo, useState } from "react";

import type { AgentRuleRow, AgentRulesPayload } from "../../api/studioTypes";
import { useIndexSort, type IndexColumn } from "../../lib/indexSort";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { WhyDialog } from "../ui/WhyDialog";
import { SortableHead } from "./StudioIndex";
import {
  RULES_PAGE,
  adapterTitle,
  breaksButtonName,
  brokenCountOf,
  matchesRuleFilter,
  sortRuleRows,
  type RulesSortKey,
} from "./agentRules";
import { RuleBreaksDialog, type BreaksQuery } from "./RuleBreaksDialog";
import "./AgentRulesTab.css";
import "./StudioIndex.css";

const COLUMNS: IndexColumn<RulesSortKey>[] = [
  { key: "rule", label: "Rule", numeric: false, first: "ascending" },
  { key: "stopped", label: "Stopped by", numeric: false, sortable: false },
  { key: "broken", label: "Broken", numeric: true, first: "descending" },
];

export interface RulesQuery {
  data: AgentRulesPayload | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => unknown;
}

export interface AgentRulesTabProps {
  slug: string;
  rules: RulesQuery;
  breaks: BreaksQuery;
  onOpenBreaks?: (ruleId: string) => void;
  onCloseBreaks?: () => void;
}

function StoppedBy({ row }: { row: AgentRuleRow }) {
  const gaps = row.fallback_gaps ?? [];
  return (
    <span className="agent-rules-stopped">
      {row.stopped_by}
      {gaps.map((gap) => {
        const adapter = adapterTitle(gap.adapter);
        const label = `Does not hold on ${adapter}`;
        return (
          <WhyDialog key={gap.adapter} label={label} title={row.stopped_by} trigger={label}>
            {gap.reason}
          </WhyDialog>
        );
      })}
    </span>
  );
}

function BrokenCell({
  row,
  open,
  onOpen,
}: {
  row: AgentRuleRow;
  open: boolean;
  onOpen: (row: AgentRuleRow) => void;
}) {
  const count = brokenCountOf(row);
  if (count > 0) {
    return (
      <Button
        variant="plain"
        className="agent-rules-count"
        aria-label={breaksButtonName(count)}
        disabled={open}
        onClick={() => onOpen(row)}
      >
        {row.broken_label}
      </Button>
    );
  }
  return <span className={row.broken_label === "Not measured" ? "studio-index-muted" : undefined}>{row.broken_label}</span>;
}

function RulesTable({
  heading,
  headingId,
  empty,
  rows,
  openRuleId,
  onOpen,
}: {
  heading: string;
  headingId: string;
  empty: string;
  rows: AgentRuleRow[];
  openRuleId: string | null;
  onOpen: (row: AgentRuleRow) => void;
}) {
  const [query, setQuery] = useState("");
  const { sort, onSort } = useIndexSort<RulesSortKey>({ key: "broken", dir: "descending" });
  const filtered = useMemo(
    () => sortRuleRows(rows.filter((row) => matchesRuleFilter(row, query)), sort.key, sort.dir),
    [rows, query, sort.key, sort.dir],
  );
  const showFilter = rows.length > RULES_PAGE;

  return (
    <section className="agent-rules-section" aria-labelledby={headingId}>
      <h3 id={headingId} className="studio-record-section-title">
        {heading}
      </h3>
      {showFilter ? (
        <Input
          type="search"
          className="studio-index-filter"
          aria-label="Filter rules"
          placeholder="Filter rules"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      ) : null}
      {rows.length === 0 ? (
        <p className="studio-record-muted">{empty}</p>
      ) : (
        <table className="studio-index-table agent-rules-table">
          <SortableHead columns={COLUMNS} sort={sort} onSort={onSort} />
          <tbody>
            {filtered.map((row) => (
              <tr key={row.id}>
                <th scope="row" className="agent-rules-text">
                  {row.text}
                </th>
                <td data-label="Stopped by">
                  <StoppedBy row={row} />
                </td>
                <td className="num" data-label="Broken">
                  <BrokenCell row={row} open={openRuleId === row.id} onOpen={onOpen} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

export function AgentRulesTab({ rules, breaks, onOpenBreaks, onCloseBreaks }: AgentRulesTabProps) {
  const [openRule, setOpenRule] = useState<AgentRuleRow | null>(null);

  const close = () => {
    setOpenRule(null);
    onCloseBreaks?.();
  };

  const open = (row: AgentRuleRow) => {
    setOpenRule(row);
    onOpenBreaks?.(row.id);
  };

  if (rules.isPending) {
    return <PaneSkeleton variant="list" rows={6} label="Loading this agent's rules…" />;
  }
  if (rules.isError || !rules.data) {
    return (
      <div className="agent-rules-error" role="alert">
        <span>Could not load this agent's rules: {describeError(rules.error, "the request failed")}</span>
        <Button variant="secondary" onClick={() => void rules.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const own = rules.data.own_rules;
  const every = rules.data.every_agent_rules;
  if (own.length === 0 && every.length === 0) {
    return (
      <div className="agent-rules-empty">
        <p>No rules stored for this agent. Try again after the server has filled them.</p>
        <Button variant="secondary" onClick={() => void rules.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  return (
    <div className="agent-rules">
      <RulesTable
        heading="This agent's rules"
        headingId="agent-own-rules"
        empty="This agent has no rules of its own."
        rows={own}
        openRuleId={openRule?.id ?? null}
        onOpen={open}
      />
      <RulesTable
        heading="Rules every agent has"
        headingId="agent-every-rules"
        empty="No rules that every agent has."
        rows={every}
        openRuleId={openRule?.id ?? null}
        onOpen={open}
      />
      <RuleBreaksDialog
        open={openRule !== null}
        ruleText={openRule?.text ?? ""}
        breaks={breaks}
        onClose={close}
      />
    </div>
  );
}
