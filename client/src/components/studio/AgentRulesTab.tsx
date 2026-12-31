/**
 * A saved agent's Rules tab: which rules it has, what stops each one, and how
 * often measured runs broke it. Two tables — this agent's rules, and the rules
 * every agent has — with a dialog over a positive broken count, and a form that
 * turns a rule into a check the server holds.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import type { AgentRuleRow, AgentRulesPayload } from "../../api/studioTypes";
import { useIndexSort, type IndexColumn } from "../../lib/indexSort";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { SortableHead } from "./StudioIndex";
import {
  RULES_PAGE,
  breaksButtonName,
  brokenCountOf,
  matchesRuleFilter,
  sortRuleRows,
  type RulesSortKey,
} from "./agentRules";
import { RuleCheckForm } from "./RuleCheckForm";
import { RuleGaps } from "./RuleGaps";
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
  refetch: () => Promise<unknown>;
}

export interface AgentRulesTabProps {
  slug: string;
  agentName: string;
  rules: RulesQuery;
  breaks: BreaksQuery;
  onOpenBreaks?: (ruleId: string) => void;
  onCloseBreaks?: () => void;
}

function StoppedBy({ row }: { row: AgentRuleRow }) {
  return (
    <span className="agent-rules-stopped">
      {row.stopped_by}
      <RuleGaps gaps={row.fallback_gaps ?? []} title={row.stopped_by} />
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
        title={row.broken_label}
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
  onEdit,
}: {
  heading: string;
  headingId: string;
  empty: string;
  rows: AgentRuleRow[];
  openRuleId: string | null;
  onOpen: (row: AgentRuleRow) => void;
  onEdit: (row: AgentRuleRow) => void;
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
          <SortableHead columns={COLUMNS} sort={sort} onSort={onSort} trailing="Check" />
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
                <td className="num">
                  {row.editable ? (
                    <Button
                      variant="secondary"
                      compact
                      data-rule-check={row.id}
                      aria-label={`${row.check?.enabled ? "Edit" : "Enforce…"} ${row.text}`}
                      onClick={() => onEdit(row)}
                    >
                      {row.check?.enabled ? "Edit" : "Enforce…"}
                    </Button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

/** The rule whose check is being edited, kept in the address so Back leaves the form. */
export const RULE_PARAM = "rule";

export function AgentRulesTab({ slug, agentName, rules, breaks, onOpenBreaks, onCloseBreaks }: AgentRulesTabProps) {
  const [openRule, setOpenRule] = useState<AgentRuleRow | null>(null);

  const [params, setParams] = useSearchParams();
  const editingId = params.get(RULE_PARAM);
  const tables = useRef<HTMLDivElement>(null);
  const cameFrom = useRef<string | null>(null);
  // Leaving the form, by Back too, returns focus to the row it was opened from.
  useEffect(() => {
    if (editingId) {
      cameFrom.current = editingId;
      return;
    }
    if (!cameFrom.current) return;
    const buttons = tables.current?.querySelectorAll<HTMLElement>("[data-rule-check]") ?? [];
    [...buttons].find((button) => button.dataset.ruleCheck === cameFrom.current)?.focus();
    cameFrom.current = null;
  }, [editingId]);

  const showForm = (ruleId: string | null) => {
    const next = new URLSearchParams(params);
    if (ruleId) next.set(RULE_PARAM, ruleId);
    else next.delete(RULE_PARAM);
    setParams(next, { replace: !ruleId });
  };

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
    return <LoadFailed what="This agent’s rules" error={rules.error} onRetry={rules.refetch} />;
  }

  const own = rules.data.own_rules;
  const every = rules.data.every_agent_rules;
  if (own.length === 0 && every.length === 0) {
    return (
      <NothingYet
        title="No rules stored for this agent"
        action={
          <Button variant="secondary" onClick={() => void rules.refetch()}>
            Try again
          </Button>
        }
      />
    );
  }

  const editing = [...own, ...every].find((row) => row.id === editingId && row.editable);
  return (
    <>
      {editing ? (
        <RuleCheckForm
          key={editing.id}
          slug={slug}
          agentName={agentName}
          rule={editing}
          gaps={rules.data.check_gaps}
          onDone={() => showForm(null)}
        />
      ) : null}
      {/* Hidden, not unmounted: the filter and sort are there on the way back. */}
      <div className="agent-rules" ref={tables} hidden={Boolean(editing)}>
        <RulesTable
          heading="This agent's rules"
          headingId="agent-own-rules"
          empty="This agent has no rules of its own."
          rows={own}
          openRuleId={openRule?.id ?? null}
          onOpen={open}
          onEdit={(row) => showForm(row.id)}
        />
        <RulesTable
          heading="Rules every agent has"
          headingId="agent-every-rules"
          empty="No rules that every agent has."
          rows={every}
          openRuleId={openRule?.id ?? null}
          onOpen={open}
          onEdit={(row) => showForm(row.id)}
        />
        <RuleBreaksDialog
          open={openRule !== null}
          ruleText={openRule?.text ?? ""}
          breaks={breaks}
          onClose={close}
        />
      </div>
    </>
  );
}
