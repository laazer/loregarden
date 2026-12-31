/**
 * A saved agent's Rules tab: which rules it has, what stops each one, and how
 * often measured runs broke it. Two tables — this agent's rules, and the rules
 * every agent has — with a dialog over a positive broken count, a form that turns a
 * rule into a check the server holds, and a search that adding a rule starts from.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import type { AgentRuleRow, AgentRulesPayload } from "../../api/studioTypes";
import { STUDIO_NEW_RESOURCE } from "../../lib/appNavigation";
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
import { UPDATES_STOP } from "./promptRecord";
import { RuleCheckForm, type RuleDraft } from "./RuleCheckForm";
import { RuleFinder } from "./RuleFinder";
import { RuleGaps } from "./RuleGaps";
import { UnmeasuredRuns } from "./UnmeasuredRuns";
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
  /** Adding a rule to the prompt stops the updates it gets from its file. */
  stopsUpdates?: boolean;
  /** The agent has edits that are not saved, which a new prompt version would drop. */
  unsaved?: boolean;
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
  revealId,
  onRevealed,
  onOpen,
  onEdit,
  onAdd,
}: {
  heading: string;
  headingId: string;
  empty: string;
  rows: AgentRuleRow[];
  openRuleId: string | null;
  /** A row to bring into view and focus, whatever the filter hides. */
  revealId: string | null;
  onRevealed: () => void;
  onOpen: (row: AgentRuleRow) => void;
  onEdit: (row: AgentRuleRow) => void;
  onAdd?: () => void;
}) {
  const [query, setQuery] = useState("");
  const { sort, onSort } = useIndexSort<RulesSortKey>({ key: "broken", dir: "descending" });
  const filtered = useMemo(
    () => sortRuleRows(rows.filter((row) => matchesRuleFilter(row, query)), sort.key, sort.dir),
    [rows, query, sort.key, sort.dir],
  );
  const showFilter = rows.length > RULES_PAGE;
  const revealed = useRef<HTMLTableCellElement>(null);
  const mine = Boolean(revealId) && rows.some((row) => row.id === revealId);
  useEffect(() => {
    if (!mine) return;
    if (query) return setQuery("");
    revealed.current?.focus();
    revealed.current?.scrollIntoView?.({ block: "center" });
    onRevealed();
  }, [mine, query, onRevealed]);

  return (
    <section className="agent-rules-section" aria-labelledby={headingId}>
      <div className="agent-rules-heading">
        <h3 id={headingId} className="studio-record-section-title">
          {heading}
        </h3>
        {onAdd ? (
          <Button variant="secondary" compact data-rule-check={STUDIO_NEW_RESOURCE} onClick={onAdd}>
            Add rule
          </Button>
        ) : null}
      </div>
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
                <th
                  scope="row"
                  className="agent-rules-text"
                  ref={row.id === revealId ? revealed : undefined}
                  tabIndex={row.id === revealId ? -1 : undefined}
                >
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

export function AgentRulesTab({
  slug,
  agentName,
  rules,
  breaks,
  stopsUpdates = false,
  unsaved = false,
  onOpenBreaks,
  onCloseBreaks,
}: AgentRulesTabProps) {
  const [openRule, setOpenRule] = useState<AgentRuleRow | null>(null);
  // Adding: what was searched for, kept on the way back from the form, and what was picked.
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<RuleDraft | null>(null);
  const [revealId, setRevealId] = useState<string | null>(null);
  const onRevealed = useCallback(() => setRevealId(null), []);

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
    setPicked(null);
    setQuery("");
    if (!cameFrom.current) return;
    const buttons = tables.current?.querySelectorAll<HTMLElement>("[data-rule-check]") ?? [];
    const button = [...buttons].find((one) => one.dataset.ruleCheck === cameFrom.current);
    button?.focus();
    button?.scrollIntoView?.({ block: "center" }); // focus alone can leave it under the page's header
    cameFrom.current = null;
  }, [editingId]);

  const showForm = (ruleId: string | null) => {
    const next = new URLSearchParams(params);
    if (ruleId) next.set(RULE_PARAM, ruleId);
    else next.delete(RULE_PARAM);
    setParams(next, { replace: !ruleId });
  };

  /** The rule's form, or its row when it is one the server holds and nobody edits. */
  const openHeld = (ruleId: string) => {
    const held = [...(rules.data?.own_rules ?? []), ...(rules.data?.every_agent_rules ?? [])];
    if (held.find((row) => row.id === ruleId)?.editable) return showForm(ruleId);
    cameFrom.current = null;
    setRevealId(ruleId);
    showForm(null);
  };

  const done = (savedId?: string) => {
    if (savedId) cameFrom.current = savedId;
    showForm(null);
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
  const adding = editingId === STUDIO_NEW_RESOURCE;
  if (own.length === 0 && every.length === 0 && !adding) {
    return (
      <NothingYet
        title="No rules stored for this agent"
        action={
          <>
            <Button variant="secondary" data-rule-check={STUDIO_NEW_RESOURCE} onClick={() => showForm(STUDIO_NEW_RESOURCE)}>
              Add rule
            </Button>
            <Button variant="secondary" onClick={() => void rules.refetch()}>
              Try again
            </Button>
          </>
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
          onBack={() => done()}
          onOpenRule={openHeld}
          onDone={done}
        />
      ) : null}
      {adding && !picked ? (
        <RuleFinder
          slug={slug}
          held={[...own, ...every]}
          query={query}
          onQuery={setQuery}
          onPick={({ text, check }, inPrompt) =>
            setPicked({
              id: null,
              text,
              check: check && { ...check, enabled: false, every_agent: false },
              inPrompt,
            })
          }
          onOpen={openHeld}
          onCancel={() => done()}
        />
      ) : null}
      {adding && picked ? (
        <RuleCheckForm
          slug={slug}
          agentName={agentName}
          rule={picked}
          gaps={rules.data.check_gaps}
          backLabel="← Choose another rule"
          onBack={() => setPicked(null)}
          onOpenRule={openHeld}
          promptEffect={`It goes into ${agentName}’s prompt too.${stopsUpdates ? ` ${UPDATES_STOP}` : ""}`}
          promptBlocked={unsaved ? "Not saved: save this agent’s other changes first." : null}
          onDone={done}
        />
      ) : null}
      {/* Hidden, not unmounted: the filter and sort are there on the way back. */}
      <div className="agent-rules" ref={tables} hidden={Boolean(editing) || adding}>
        <UnmeasuredRuns count={rules.data.unmeasured_runs} />
        <RulesTable
          heading="This agent's rules"
          headingId="agent-own-rules"
          empty="This agent has no rules of its own."
          rows={own}
          openRuleId={openRule?.id ?? null}
          revealId={revealId}
          onRevealed={onRevealed}
          onAdd={() => showForm(STUDIO_NEW_RESOURCE)}
          onOpen={open}
          onEdit={(row) => showForm(row.id)}
        />
        <RulesTable
          heading="Rules every agent has"
          headingId="agent-every-rules"
          empty="No rules that every agent has."
          rows={every}
          openRuleId={openRule?.id ?? null}
          revealId={revealId}
          onRevealed={onRevealed}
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
