/**
 * Adding a rule starts here: one search over the rules that already exist, in this
 * agent's prompt and on other agents, and what was typed as a new one when none fits.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { api } from "../../api/client";
import type { AgentRuleChoice, AgentRuleRow } from "../../api/studioTypes";
import { LoadFailed, NoMatches } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { RULES_PAGE, blocksLabel, matchesChoice, namesLabel, sameRuleText } from "./agentRules";
import "./RuleFinder.css";

interface Props {
  slug: string;
  /** Every rule on the agent's tab, its own and the shared ones. */
  held: readonly AgentRuleRow[];
  query: string;
  onQuery: (query: string) => void;
  onPick: (choice: AgentRuleChoice, inPrompt: boolean) => void;
  onOpen: (ruleId: string) => void;
  onCancel: () => void;
}

function Group<T>({ title, rows, children }: { title: string; rows: readonly T[]; children: (row: T) => ReactNode }) {
  const id = useId();
  const [shown, setShown] = useState(RULES_PAGE);
  if (rows.length === 0) return null;
  return (
    <section className="agent-rules-section" aria-labelledby={id}>
      <h3 id={id} className="studio-record-section-title">
        {title}
      </h3>
      <ul className="rule-finder-list">{rows.slice(0, shown).map(children)}</ul>
      {rows.length > shown ? (
        <Button variant="secondary" compact className="rule-finder-more" onClick={() => setShown(shown + RULES_PAGE)}>
          Show more
        </Button>
      ) : null}
    </section>
  );
}

function Choice({ text, who, blocks, onPick }: { text: string; who?: string; blocks?: string; onPick: () => void }) {
  return (
    <li>
      <Button variant="plain" className="rule-finder-choice" onClick={onPick}>
        <span className="rule-finder-text">{text}</span>
        {who ? <span className="rule-finder-who">{who}</span> : null}
        {blocks ? <span className="rule-finder-blocks">{blocks}</span> : null}
      </Button>
    </li>
  );
}

export function RuleFinder({ slug, held, query, onQuery, onPick, onOpen, onCancel }: Props) {
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const choices = useQuery({
    queryKey: ["studio-agent-rule-choices", slug],
    queryFn: () => api.studioAgentRuleChoices(slug),
    // Said in the lists' place, with a retry.
    meta: { suppressErrorToast: true },
  });
  useEffect(() => field.current?.focus(), []);

  const typed = query.trim();
  const already = typed ? held.filter((rule) => matchesChoice(rule, typed)) : [];
  const inPrompt = (choices.data?.in_prompt ?? []).filter((choice) => matchesChoice(choice, typed));
  const others = (choices.data?.on_other_agents ?? []).filter((choice) => matchesChoice(choice, typed));
  const exact = already.some((rule) => sameRuleText(rule.text, typed));
  const nothing = Boolean(choices.data) && !already.length && !inPrompt.length && !others.length;

  return (
    <div className="rule-finder">
      <Button variant="plain" className="studio-record-back rule-check-back" onClick={onCancel}>
        ← Rules
      </Button>
      <div className="studio-field">
        <label htmlFor={`${id}-q`} className="studio-field-label">
          Find or write a rule
        </label>
        <Input
          id={`${id}-q`}
          ref={field}
          type="search"
          className="studio-input"
          autoComplete="off"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
        />
      </div>
      {exact ? null : (
        <Button
          variant="secondary"
          className="rule-finder-new"
          onClick={() => onPick({ text: typed, agents: [], check: null }, false)}
        >
          {typed ? `Write “${typed}” as a new rule` : "Write a new rule"}
        </Button>
      )}
      <Group title="Already on this agent" rows={already}>
        {(rule) => <Choice key={rule.id} text={rule.text} who={rule.stopped_by === "Nothing" ? undefined : rule.stopped_by} onPick={() => onOpen(rule.id)} />}
      </Group>
      {choices.isPending ? (
        <PaneSkeleton variant="list" rows={6} label="Loading the rules there are…" />
      ) : choices.isError ? (
        <LoadFailed what="The rules to pick from" error={choices.error} onRetry={choices.refetch} />
      ) : (
        <>
          <Group title="In its prompt, not on this tab" rows={inPrompt}>
            {(choice) => <Choice key={choice.text} text={choice.text} onPick={() => onPick(choice, true)} />}
          </Group>
          <Group title="On other agents" rows={others}>
            {(choice) => (
              <Choice
                key={`${choice.agents.join()} ${choice.text}`}
                text={choice.text}
                who={namesLabel(choice.agents)}
                blocks={choice.check ? blocksLabel(choice.check) : undefined}
                onPick={() => onPick(choice, false)}
              />
            )}
          </Group>
          {nothing && typed ? (
            <NoMatches
              title={`No rule matches “${typed}”`}
              clearLabel="Clear the search"
              onClear={() => {
                onQuery("");
                field.current?.focus();
              }}
            />
          ) : null}
          {nothing && !typed ? <p className="studio-record-muted">No other agent has a rule to copy.</p> : null}
        </>
      )}
    </div>
  );
}
