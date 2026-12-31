/**
 * Turns one rule into a check the server holds: what to look for, what happens
 * when a run breaks it, and which agents it covers. It applies from the next run.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type {
  AgentRuleCheckBody,
  AgentRuleRow,
  AgentRulesPayload,
  RuleBreakAction,
  RuleCheckKind,
} from "../../api/studioTypes";
import { failureReason } from "../../lib/failureReason";
import { pushToast } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { Textarea } from "../ui/Textarea";
import { withSavedRule } from "./agentRules";
import { RuleGaps } from "./RuleGaps";
import "./RuleCheckForm.css";

type FieldName = "text" | "patterns" | "exceptions";

interface KindCopy {
  label: string;
  patterns: string;
  empty: string;
  example: string;
  actions: RuleBreakAction[];
}

const KINDS: Record<RuleCheckKind, KindCopy> = {
  files: {
    label: "Files it changes",
    patterns: "May not change",
    empty: "Name the files.",
    example: "client/src/test/\n*.lock",
    actions: ["send_back", "ask", "record"],
  },
  commands: {
    label: "Commands it runs",
    patterns: "May not run",
    empty: "Name a command.",
    example: "git push\nnpm publish",
    actions: ["refuse", "ask", "record"],
  },
  required_tool: {
    label: "Tools it must use",
    patterns: "Must use",
    empty: "Name a tool.",
    example: "loregarden_find_code",
    actions: ["send_back", "ask", "record"],
  },
};

const ACTIONS: Record<RuleBreakAction, string> = {
  send_back: "Send it back to the agent",
  refuse: "Refuse the command",
  ask: "Ask me",
  record: "Only record it",
};

const linesOf = (text: string) => text.split("\n").filter((line) => line.trim());

/** The field a refused save names, and what is wrong with it. */
function refusedField(error: unknown): { field: FieldName | null; message: string } | null {
  if (!(error instanceof ApiError) || error.status !== 422) return null;
  const detail = error.detail as { field?: string; message?: string } | null | undefined;
  if (!detail || typeof detail.message !== "string") return null;
  const field = (["text", "patterns", "exceptions"] as const).find((name) => name === detail.field);
  return { field: field ?? null, message: detail.message };
}

interface Props {
  slug: string;
  agentName: string;
  rule: AgentRuleRow;
  gaps: AgentRulesPayload["check_gaps"];
  onDone: () => void;
}

export function RuleCheckForm({ slug, agentName, rule, gaps, onDone }: Props) {
  const id = useId();
  const qc = useQueryClient();
  const check = rule.check ?? null;
  const [text, setText] = useState(rule.text);
  const [kind, setKind] = useState<RuleCheckKind>(check?.kind ?? "files");
  // Kept per kind, so looking at another kind does not lose what was typed.
  const [patterns, setPatterns] = useState<Partial<Record<RuleCheckKind, string>>>(
    check ? { [check.kind]: check.patterns.join("\n") } : {},
  );
  const [exceptions, setExceptions] = useState(check?.exceptions.join("\n") ?? "");
  const [picked, setPicked] = useState<RuleBreakAction>(check?.on_break ?? "send_back");
  const [everyAgent, setEveryAgent] = useState(check?.every_agent ?? false);
  const [problem, setProblem] = useState<{ field: FieldName | null; message: string } | null>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const patternsRef = useRef<HTMLTextAreaElement>(null);
  const exceptionsRef = useRef<HTMLTextAreaElement>(null);
  const fields = { text: textRef, patterns: patternsRef, exceptions: exceptionsRef };
  const copy = KINDS[kind];
  const onBreak = copy.actions.includes(picked) ? picked : copy.actions[0];

  useEffect(() => textRef.current?.focus(), []);

  const refuse = (field: FieldName | null, message: string) => {
    setProblem({ field, message });
    if (field) fields[field].current?.focus();
  };

  const write = useMutation({
    // Said beside the button that failed, with what was typed still in the form.
    meta: { suppressErrorToast: true },
    mutationFn: (body: AgentRuleCheckBody | null) =>
      body
        ? api.saveStudioAgentRuleCheck(slug, rule.id, body)
        : api.turnOffStudioAgentRuleCheck(slug, rule.id),
    onSuccess: (saved, body) => {
      qc.setQueryData<AgentRulesPayload>(["studio-agent-rules", slug], (rules) => rules && withSavedRule(rules, saved));
      // Every agent's, since a check can cover them all.
      void qc.invalidateQueries({ queryKey: ["studio-agent-rules"] });
      void qc.invalidateQueries({ queryKey: ["studio-agent-rule-breaks"] });
      pushToast({ tone: "success", title: body ? "On from the next run." : "Turned off." });
      onDone();
    },
    onError: (error) => {
      const refused = refusedField(error);
      if (refused) refuse(refused.field, refused.message);
      else refuse(null, `Not saved: ${failureReason(error)}`);
    },
  });

  const submit = () => {
    if (write.isPending) return;
    const lines = linesOf(patterns[kind] ?? "");
    if (!text.trim()) return refuse("text", "Write the rule.");
    if (!lines.length) return refuse("patterns", copy.empty);
    setProblem(null);
    write.mutate({
      text,
      kind,
      patterns: lines,
      exceptions: kind === "files" ? linesOf(exceptions) : [],
      on_break: onBreak,
      every_agent: everyAgent,
    });
  };

  const fieldProps = (name: FieldName) => ({
    id: `${id}-${name}`,
    readOnly: write.isPending,
    "aria-invalid": problem?.field === name || undefined,
    "aria-describedby": problem?.field === name ? `${id}-problem` : undefined,
  });
  const lines = (name: "patterns" | "exceptions", label: string, value: string, onText: (text: string) => void, placeholder?: string) => (
    <div className="studio-field">
      <label htmlFor={`${id}-${name}`} className="studio-field-label">
        {label}
      </label>
      <Textarea
        {...fieldProps(name)}
        ref={fields[name]}
        className="studio-textarea rule-check-lines"
        rows={3}
        spellCheck={false}
        placeholder={placeholder}
        value={value}
        onChange={(event) => {
          onText(event.target.value);
          setProblem(null);
        }}
      />
    </div>
  );
  const radio = (group: string, label: ReactNode, checked: boolean, onPick: () => void) => (
    <label key={String(label)} className="rule-check-choice">
      <Input type="radio" name={`${id}-${group}`} checked={checked} disabled={write.isPending} onChange={onPick} />
      {label}
    </label>
  );

  return (
    <form
      className="rule-check-form"
      aria-label="Rule check"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <Button variant="plain" className="studio-record-back rule-check-back" onClick={onDone}>
        ← Rules
      </Button>
      {check?.problem ? (
        <p className="rl-warn" role="alert">
          {check.problem}
        </p>
      ) : null}
      <div className="studio-field">
        <label htmlFor={`${id}-text`} className="studio-field-label">
          Rule
        </label>
        <Textarea
          {...fieldProps("text")}
          ref={fields.text}
          className="studio-textarea rule-check-text"
          rows={1}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setProblem(null);
          }}
        />
      </div>
      <div role="group" aria-labelledby={`${id}-kind`}>
        <span id={`${id}-kind`} className="studio-field-label rule-check-label">
          Check
        </span>
        <div className="role-field-views rule-check-kinds">
          {(Object.keys(KINDS) as RuleCheckKind[]).map((name) => (
            <Button
              key={name}
              variant="secondary"
              aria-pressed={kind === name}
              disabled={write.isPending}
              onClick={() => {
                setKind(name);
                setProblem(null);
              }}
            >
              {KINDS[name].label}
            </Button>
          ))}
        </div>
      </div>
      <div className="rule-check-pair">
        {lines("patterns", copy.patterns, patterns[kind] ?? "", (value) => setPatterns({ ...patterns, [kind]: value }), copy.example)}
        {kind === "files" ? lines("exceptions", "Except", exceptions, setExceptions) : null}
      </div>
      <fieldset className="rule-check-choices">
        <legend className="studio-field-label">When it breaks the rule</legend>
        {copy.actions.map((action) => radio("action", ACTIONS[action], onBreak === action, () => setPicked(action)))}
      </fieldset>
      <fieldset className="rule-check-choices rule-check-choices--row">
        <legend className="studio-field-label">Applies to</legend>
        {radio("scope", agentName, !everyAgent, () => setEveryAgent(false))}
        {radio("scope", "Every agent", everyAgent, () => setEveryAgent(true))}
        {onBreak === "record" ? null : <RuleGaps gaps={gaps?.[kind] ?? []} title={copy.label} />}
      </fieldset>
      <div className="rule-check-actions">
        {/* aria-disabled, not disabled: a disabled button drops the focus that pressed it. */}
        <Button variant="primary" type="submit" aria-disabled={write.isPending || undefined}>
          {write.isPending ? "Saving…" : check?.enabled ? "Save" : "Turn on"}
        </Button>
        {check?.enabled ? (
          <Button variant="secondary" aria-disabled={write.isPending || undefined} onClick={() => !write.isPending && write.mutate(null)}>
            Turn off
          </Button>
        ) : null}
        <Button variant="secondary" disabled={write.isPending} onClick={onDone}>
          Cancel
        </Button>
        {problem ? (
          <p id={`${id}-problem`} className="rl-warn" role="alert">
            {problem.message}
          </p>
        ) : null}
      </div>
    </form>
  );
}
