/**
 * Turns one rule into a check the server holds: what to look for, what happens
 * when a run breaks it, and which agents it covers. It applies from the next run.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import { api } from "../../api/client";
import { ApiError } from "../../api/http";
import type {
  AgentRuleCheck,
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
import { ACTION_LABEL, PATTERNS_LABEL, sameRuleText, withSavedRule } from "./agentRules";
import { refreshPrompt } from "./promptRecord";
import { RuleGaps } from "./RuleGaps";
import { RuleTryDialog } from "./RuleTryDialog";
import "./RuleCheckForm.css";

type FieldName = "text" | "patterns" | "exceptions";

interface Problem {
  field: FieldName | null;
  message: string;
  /** The rule that is in the way, when one is. */
  ruleId?: string;
}

interface KindCopy {
  label: string;
  empty: string;
  example: string;
  actions: RuleBreakAction[];
}

const KINDS: Record<RuleCheckKind, KindCopy> = {
  files: {
    label: "Files it changes",
    empty: "Name the files.",
    example: "client/src/test/\n*.lock",
    actions: ["send_back", "ask", "record"],
  },
  commands: {
    label: "Commands it runs",
    empty: "Name a command.",
    example: "git push\nnpm publish",
    actions: ["refuse", "ask", "record"],
  },
  required_tool: {
    label: "Tools it must use",
    empty: "Name a tool.",
    example: "loregarden_find_code",
    actions: ["send_back", "ask", "record"],
  },
};

const linesOf = (text: string) => text.split("\n").filter((line) => line.trim());

/** The field a refused save names, and what is wrong with it. */
function refusedField(error: unknown): Problem | null {
  if (!(error instanceof ApiError) || error.status !== 422) return null;
  const detail = error.detail as { field?: string; message?: string; rule_id?: string } | null | undefined;
  if (!detail || typeof detail.message !== "string") return null;
  const field = (["text", "patterns", "exceptions"] as const).find((name) => name === detail.field);
  return { field: field ?? null, message: detail.message, ruleId: detail.rule_id };
}

/** A rule to write a check for: one the agent has, or one about to be added. */
export interface RuleDraft {
  /** Null until it is added. */
  id: string | null;
  text: string;
  check?: AgentRuleCheck | null;
  /** The prompt says these words already, so adding them leaves it as it is. */
  inPrompt?: boolean;
}

interface Props {
  slug: string;
  agentName: string;
  rule: RuleDraft;
  gaps: AgentRulesPayload["check_gaps"];
  backLabel?: string;
  onBack: () => void;
  onOpenRule: (ruleId: string) => void;
  /** What writing an added rule into the prompt changes. */
  promptEffect?: string;
  /** Why the prompt cannot be written to now, or null. */
  promptBlocked?: string | null;
  /** Leaves the form, for the rule that was saved if one was. */
  onDone: (savedId?: string) => void;
}

export function RuleCheckForm({
  slug,
  agentName,
  rule,
  gaps,
  backLabel = "← Rules",
  onBack,
  onOpenRule,
  promptEffect,
  promptBlocked,
  onDone,
}: Props) {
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
  const [problem, setProblem] = useState<Problem | null>(null);
  const [trying, setTrying] = useState(false);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const patternsRef = useRef<HTMLTextAreaElement>(null);
  const exceptionsRef = useRef<HTMLTextAreaElement>(null);
  const fields = { text: textRef, patterns: patternsRef, exceptions: exceptionsRef };
  const copy = KINDS[kind];
  const goesInPrompt = rule.id === null && !(rule.inPrompt && sameRuleText(text, rule.text));
  const onBreak = copy.actions.includes(picked) ? picked : copy.actions[0];

  useEffect(() => textRef.current?.focus(), []);

  const refuse = (field: FieldName | null, message: string, ruleId?: string) => {
    setProblem({ field, message, ruleId });
    if (field) fields[field].current?.focus();
  };

  const write = useMutation({
    // Said beside the button that failed, with what was typed still in the form.
    meta: { suppressErrorToast: true },
    mutationFn: async (body: AgentRuleCheckBody | null): Promise<{ saved: AgentRuleRow; promptVersion?: number | null }> => {
      if (rule.id === null) {
        if (!body) throw new Error("A rule that is not added has no check to turn off.");
        const added = await api.addStudioAgentRule(slug, body);
        return { saved: added.rule, promptVersion: added.prompt_version };
      }
      return {
        saved: body
          ? await api.saveStudioAgentRuleCheck(slug, rule.id, body)
          : await api.turnOffStudioAgentRuleCheck(slug, rule.id),
      };
    },
    onSuccess: ({ saved, promptVersion }, body) => {
      qc.setQueryData<AgentRulesPayload>(["studio-agent-rules", slug], (rules) => rules && withSavedRule(rules, saved));
      // Every agent's, since a check can cover them all.
      void qc.invalidateQueries({ queryKey: ["studio-agent-rules"] });
      void qc.invalidateQueries({ queryKey: ["studio-agent-rule-breaks"] });
      void qc.invalidateQueries({ queryKey: ["studio-agent-rule-choices"] });
      if (promptVersion) void refreshPrompt(qc, { kind: "agent", slug });
      const on = promptVersion ? `On from the next run. Added to the prompt as v${promptVersion}.` : "On from the next run.";
      pushToast({ tone: "success", title: body ? on : "Turned off." });
      onDone(saved.id);
    },
    onError: (error) => {
      const refused = refusedField(error);
      if (refused) refuse(refused.field, refused.message, refused.ruleId);
      else refuse(null, `Not saved: ${failureReason(error)}`);
    },
  });

  const attempt = useMutation({
    meta: { suppressErrorToast: true },
    mutationFn: (body: Omit<AgentRuleCheckBody, "text">) => api.tryStudioAgentRuleCheck(slug, body),
    onError: (error) => {
      const refused = refusedField(error);
      if (!refused) return; // the dialog says it, with a retry
      setTrying(false);
      refuse(refused.field, refused.message);
    },
  });

  /** The check as typed, or null once the field that lacks something is named. */
  const typedCheck = (): Omit<AgentRuleCheckBody, "text"> | null => {
    const lines = linesOf(patterns[kind] ?? "");
    if (!lines.length) {
      refuse("patterns", copy.empty);
      return null;
    }
    setProblem(null);
    return {
      kind,
      patterns: lines,
      exceptions: kind === "files" ? linesOf(exceptions) : [],
      on_break: onBreak,
      every_agent: everyAgent,
    };
  };

  const submit = () => {
    if (write.isPending) return;
    if (!text.trim()) return refuse("text", "Write the rule.");
    const typed = typedCheck();
    if (!typed) return;
    if (goesInPrompt && promptBlocked) return refuse(null, promptBlocked);
    write.mutate({ text, ...typed });
  };

  const tryIt = () => {
    const typed = typedCheck();
    if (!typed) return;
    setTrying(true);
    attempt.mutate(typed);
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
      <Button variant="plain" className="studio-record-back rule-check-back" onClick={onBack}>
        {backLabel}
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
        {lines("patterns", PATTERNS_LABEL[kind], patterns[kind] ?? "", (value) => setPatterns({ ...patterns, [kind]: value }), copy.example)}
        {kind === "files" ? lines("exceptions", "Except", exceptions, setExceptions) : null}
      </div>
      <fieldset className="rule-check-choices">
        <legend className="studio-field-label">When it breaks the rule</legend>
        {copy.actions.map((action) => radio("action", ACTION_LABEL[action], onBreak === action, () => setPicked(action)))}
      </fieldset>
      <fieldset className="rule-check-choices rule-check-choices--row">
        <legend className="studio-field-label">Applies to</legend>
        {radio("scope", agentName, !everyAgent, () => setEveryAgent(false))}
        {radio("scope", "Every agent", everyAgent, () => setEveryAgent(true))}
        {onBreak === "record" ? null : <RuleGaps gaps={gaps?.[kind] ?? []} title={copy.label} />}
      </fieldset>
      {goesInPrompt && promptEffect ? <p className="agent-save-effect">{promptEffect}</p> : null}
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
        <Button variant="secondary" disabled={write.isPending} onClick={() => onDone()}>
          Cancel
        </Button>
        <Button variant="secondary" disabled={write.isPending} onClick={tryIt}>
          Try on past runs…
        </Button>
        {problem ? (
          <p id={`${id}-problem`} className="rl-warn" role="alert">
            {problem.message}{" "}
            {problem.ruleId ? (
              <Button variant="plain" className="rule-check-open" onClick={() => onOpenRule(problem.ruleId!)}>
                Open it
              </Button>
            ) : null}
          </p>
        ) : null}
      </div>
      <RuleTryDialog
        open={trying}
        tried={attempt.data}
        error={attempt.error}
        onRetry={async () => tryIt()}
        onClose={() => setTrying(false)}
      />
    </form>
  );
}
