import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import type { AgentQuestion, Approval } from "../api/client";
import {
  defaultAnswers,
  isOverride,
  operatorQuestionMeta,
  optionsNeedingWords,
  stagedAnswers,
} from "../lib/operatorQuestions";
import { ignoreNeedsConfirm, suggestIgnoreReason } from "../lib/ignoreReason";
import { parkRejectLabel } from "../utils/approvalCriteria";
import { BringInChangesButton } from "./BringInChangesButton";
import { CloseOnlyActions } from "./CloseOnlyActions";
import { PreparedActionPanel } from "./PreparedActionPanel";
import { ApprovalReviewShots } from "./ApprovalReviewShots";
import { MarkdownContent } from "./chat/MarkdownContent";
import { exitActionCategoryLabel } from "./exitActionCategories";
import { IgnoreApprovalModal } from "./IgnoreApprovalModal";
import { OperatorQuestionDetails } from "./OperatorQuestionDetails";
import { PermissionDetails } from "./PermissionDetails";
import { RejectApprovalModal } from "./RejectApprovalModal";
import { WaiveUnresolvedModal } from "./WaiveUnresolvedModal";
import { Button } from "./ui/Button";
import { Input } from "./ui/Input";
import { Select } from "./ui/Select";
import { StatusChip } from "./ui/StatusChip";
import { OperatorWords } from "./OperatorWords";
import { Textarea } from "./ui/Textarea";

export type ApprovalResolvePayload = {
  answers?: Record<string, string | string[]>;
  response?: string;
  always_allow?: boolean;
  allow_for_ticket?: boolean;
  allow_for_stage?: boolean;
  route_to_stage_key?: string;
};

function questionList(approval: Approval): AgentQuestion[] {
  if (approval.questions?.length) return approval.questions;
  try {
    const payload = JSON.parse(approval.tool_input_json || "{}") as { questions?: AgentQuestion[] };
    return payload.questions ?? [];
  } catch {
    return [];
  }
}

/**
 * Surviving names on a Rework paused card, from the payload snapshot already
 * on `tool_input_json`. Missing, unreadable, null, or blank entries are empty
 * — the card then one-click Approves and hides Retry. The server waives
 * currently persisted OPEN names, not this snapshot.
 */
function pauseUnresolvedNames(approval: Approval): string[] {
  if (approval.kind !== "rework_pause") return [];
  try {
    const payload = JSON.parse(approval.tool_input_json || "{}") as {
      unresolved_names?: unknown;
    };
    const names = payload.unresolved_names;
    if (!Array.isArray(names)) return [];
    return names.flatMap((name) => {
      if (typeof name !== "string") return [];
      const trimmed = name.trim();
      return trimmed ? [trimmed] : [];
    });
  } catch {
    return [];
  }
}

function answersComplete(
  questions: AgentQuestion[],
  answers: Record<string, string | string[]>,
  freeformResponse: string,
): boolean {
  if (freeformResponse.trim()) return true;
  return questions.every((q) => {
    const answer = answers[q.question];
    if (Array.isArray(answer)) return answer.some((part) => part.trim());
    return Boolean(answer?.trim());
  });
}

/**
 * How tall an approval body may grow in a narrow rail before it is clamped.
 * Past this, the card stops being a summary you can scan and starts pushing
 * everything else out of the drawer.
 */
const COLLAPSED_BODY_MAX_HEIGHT = 320;

/** How tall a clamped brief stands before "Show full brief" — about eight lines. */
const CLAMPED_BRIEF_MAX_HEIGHT = 150;

/**
 * Past this, a checklist item is a paragraph, not a step: the ticket-intent item
 * carries the whole ticket description. Clamped to three lines until opened.
 */
const LONG_CHECKLIST_ITEM_CHARS = 200;

/**
 * True once `node` is taller than `maxHeight`. Observed rather than measured
 * once: markdown settles after the first paint.
 */
function useOverflows(enabled: boolean, maxHeight: number, resetKey: string) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [overflows, setOverflows] = useState(false);
  useEffect(() => {
    if (!enabled) {
      setOverflows(false);
      return;
    }
    const node = ref.current;
    if (!node) return;
    const measure = () => setOverflows(node.scrollHeight > maxHeight);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [enabled, maxHeight, resetKey]);
  return { ref, overflows };
}

/**
 * The gate brief restates the ticket — title, description, often a frozen spec
 * — and on real tickets runs 6–40 KB. Shown in full it buries the decision under
 * it; clamped, the first lines say what is being signed off and the rest is one
 * click away, in place.
 */
function ClampedBrief({ resetKey, children }: { resetKey: string; children: ReactNode }) {
  const { ref, overflows } = useOverflows(true, CLAMPED_BRIEF_MAX_HEIGHT, resetKey);
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [resetKey]);
  const clamped = overflows && !open;
  return (
    <div className="approval-brief">
      <div
        ref={ref}
        className={clamped ? "approval-brief-body approval-brief-body--clamped" : "approval-brief-body"}
        style={clamped ? { maxHeight: CLAMPED_BRIEF_MAX_HEIGHT } : undefined}
      >
        {children}
      </div>
      {overflows ? (
        <Button variant="plain" className="approval-inline-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Show less" : "Show full brief"}
        </Button>
      ) : null}
    </div>
  );
}

export function ApprovalCard({
  approval,
  onApprove,
  onReject,
  onRecheck,
  onInspect,
  onIgnore,
  hasDuplicate = false,
  isSubmitting,
  compact = false,
  showWorkspace = true,
  collapsible = false,
  clampBrief = false,
  inspectLabel = "Inspect",
  onExpand,
  impactText,
  stagedAnswer,
  onOpenReview,
  focusTitle = false,
}: {
  approval: Approval;
  onApprove: (payload?: ApprovalResolvePayload) => void;
  onReject: (payload?: ApprovalResolvePayload) => void;
  /** Prefer this for recheck-only exit-action gates; falls back to onApprove when omitted. */
  onRecheck?: (payload?: ApprovalResolvePayload) => void;
  onInspect?: () => void;
  /** Close the card with a reason instead of deciding it. Omitted, no button. */
  onIgnore?: (reason: string) => void;
  /** Another pending card on the same ticket has this title; feeds the suggested reason. */
  hasDuplicate?: boolean;
  isSubmitting?: boolean;
  compact?: boolean;
  /**
   * Whether the subtitle names the approval's workspace. `false` where a
   * heading above the card already does — the grouped inbox drawer — so the
   * slug is not repeated once per card. The reader overlay's subtitle is
   * unaffected: no heading is on screen there.
   */
  showWorkspace?: boolean;
  /** Clamp an over-tall body and offer `onExpand` instead of scrolling the rail. */
  collapsible?: boolean;
  /** Clamp a long brief in place, with its own toggle — for full-width surfaces. */
  clampBrief?: boolean;
  inspectLabel?: string;
  onExpand?: () => void;
  /** Replaces the approval's own impact — for surfaces that show part of it themselves. */
  impactText?: string;
  /** An answer the operator already stated (to Baxter), preselected for them to confirm. */
  stagedAnswer?: string;
  /**
   * Open this gate on the review page. Omitted where there is no route to open
   * it into (a container pane, the review page itself), which removes the button.
   */
  onOpenReview?: () => void;
  /**
   * Take focus on mount, on the card's own title.
   *
   * For a surface that opened the drawer *about one run* — the Machine Floor's
   * blocked and awaiting click-through — where landing on the inbox's first
   * control would make the operator hunt for the card they just asked for.
   * `-1`, so this adds a focus target and not a tab stop.
   */
  focusTitle?: boolean;
}) {
  // A decision block is asked the way an agent's question is — same payload
  // shape, same options, same answer — so it shares the whole question path.
  // An operator question is asked the same way, with the agent's default
  // preselected: the answer is a confirm or an override, never a decline.
  const isOperatorQuestion = approval.kind === "operator_question";
  const isQuestion =
    approval.kind === "cli_question" || approval.kind === "block_decision" || isOperatorQuestion;
  const isPermission = approval.kind === "cli_permission";
  // A rework pause resolves through the same routing a gate does — approve to
  // accept the stage, reject to send the work back to a stage you pick — so it
  // gets the same Routing box. It is a separate kind on the server only so that
  // an auto_approve run can never sign off its own pause.
  const isGate = approval.kind === "workflow_gate" || approval.kind === "rework_pause";
  const isHumanAction = approval.kind === "human_action";
  // A pre-dispatch check refused to let this stage start. Approving does not
  // sign off on anything — it re-runs the stage with the check waived — so it
  // must not wear the gate's "Approve", and none of the gate's affordances
  // (route back, bring in changes, acceptance checklist) mean anything here.
  const isPark = approval.kind === "stage_park";
  const questions = useMemo(() => (isQuestion ? questionList(approval) : []), [approval, isQuestion]);
  const assumption = useMemo(() => operatorQuestionMeta(approval), [approval]);
  const [picked, setAnswers] = useState<Record<string, string | string[]>>({});
  const staged = useMemo(() => stagedAnswers(questions[0], stagedAnswer), [questions, stagedAnswer]);
  // An operator question starts on the agent's default, or on the answer the
  // operator already gave in chat; a pick replaces either.
  const answers = useMemo(
    () => ({ ...defaultAnswers(approval, questions[0]?.question), ...staged.answers, ...picked }),
    [approval, questions, staged, picked],
  );
  const [typedText, setCustomText] = useState<Record<string, string>>({});
  const customText = useMemo(() => ({ ...staged.custom, ...typedText }), [staged, typedText]);
  const [freeformResponse, setFreeformResponse] = useState("");
  const [alwaysAllowWorkspace, setAlwaysAllowWorkspace] = useState(false);
  const [allowForTicket, setAllowForTicket] = useState(false);
  const [allowForStage, setAllowForStage] = useState(false);
  const [checkedItems, setCheckedItems] = useState<Record<number, boolean>>({});
  const [openItems, setOpenItems] = useState<Record<number, boolean>>({});
  const [reworkEnabled, setReworkEnabled] = useState(false);
  const [reworkStageKey, setReworkStageKey] = useState("");
  const [reworkNote, setReworkNote] = useState("");
  const [rejectModalOpen, setRejectModalOpen] = useState(false);
  const [ignoreModalOpen, setIgnoreModalOpen] = useState(false);
  const [waiveModalOpen, setWaiveModalOpen] = useState(false);
  const retryLock = useRef(false);
  // Ignoring needs no human reason: one click closes the card with one written
  // from its facts. Only a card something still waits on asks first, to say what
  // ignoring will answer it with.
  const ignoreConfirms = ignoreNeedsConfirm(approval);
  const requestIgnore = onIgnore
    ? () => (ignoreConfirms ? setIgnoreModalOpen(true) : onIgnore(suggestIgnoreReason(approval, { hasDuplicate })))
    : undefined;

  const routeOptions = isGate ? approval.route_options ?? [] : [];
  // On a human action the checklist carries the handover findings, which the
  // prepared-action panel renders under its own heading — showing them here
  // too would label them a testing checklist, which they are not.
  const checklist = isHumanAction || isPark ? [] : approval.checklist ?? [];

  const { ref: bodyRef, overflows: bodyOverflows } = useOverflows(
    collapsible,
    COLLAPSED_BODY_MAX_HEIGHT,
    approval.id,
  );

  const clamped = collapsible && bodyOverflows;

  // Focus the card the caller asked for, once, on mount. Not on every render:
  // the approvals query polls every five seconds, and re-taking focus on each
  // poll would fight whatever the operator moved to inside the card.
  const titleRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focusTitle) titleRef.current?.focus();
  }, [focusTitle]);

  useEffect(() => {
    setAnswers({});
    setCustomText({});
    setFreeformResponse("");
    setAlwaysAllowWorkspace(false);
    setAllowForTicket(false);
    setAllowForStage(false);
    setCheckedItems({});
    setOpenItems({});
    setReworkEnabled(false);
    setReworkStageKey("");
    setReworkNote("");
    setRejectModalOpen(false);
    setWaiveModalOpen(false);
    retryLock.current = false;
    // The approval object is re-fetched every poll; reset only when it is a different card.
  }, [approval.id]);

  const reworkActive = reworkEnabled && !!reworkStageKey;
  const needingWords = useMemo(() => optionsNeedingWords(approval), [approval]);
  const pickedOption = questions[0] ? answers[questions[0].question] : undefined;
  const pickNeedsWords = typeof pickedOption === "string" && needingWords.includes(pickedOption);
  const canSubmit =
    (!isQuestion || answersComplete(questions, answers, freeformResponse)) &&
    !(pickNeedsWords && !freeformResponse.trim()) &&
    (!reworkEnabled || !!reworkStageKey);

  const resolvePayload = (): ApprovalResolvePayload => ({
    always_allow: alwaysAllowWorkspace || undefined,
    allow_for_ticket: allowForTicket || undefined,
    allow_for_stage: allowForStage || undefined,
    ...(reworkActive
      ? { route_to_stage_key: reworkStageKey, response: reworkNote.trim() || undefined }
      : {}),
  });

  const submitAnswers = () => {
    const merged: Record<string, string | string[]> = { ...answers };
    for (const [question, text] of Object.entries(customText)) {
      if (text.trim()) merged[question] = text.trim();
    }
    onApprove({
      answers: Object.keys(merged).length ? merged : undefined,
      response: freeformResponse.trim() || undefined,
      ...resolvePayload(),
    });
  };

  const humanRequired = approval.human_required_actions ?? [];
  const allowedActions = approval.allowed_actions;
  const isExitActionGate = approval.kind === "workflow_gate" && humanRequired.length > 0;
  const allowApprove = Boolean(allowedActions?.includes("approve"));
  const allowRecheck = Boolean(allowedActions?.includes("recheck"));
  // Exit-action gates honour server allowed_actions; other kinds keep Approve.
  const showApprove = isExitActionGate ? allowApprove : true;
  const showRecheckPrimary = isExitActionGate && allowRecheck && !allowApprove;
  const categoryLabels = (() => {
    if (!isExitActionGate) return [] as string[];
    const seen = new Set<string>();
    const labels: string[] = [];
    for (const action of humanRequired) {
      const label = exitActionCategoryLabel(action);
      if (!seen.has(label)) {
        seen.add(label);
        labels.push(label);
      }
    }
    return labels;
  })();

  const impactMarkdown = (
    <MarkdownContent
      content={impactText ?? approval.impact}
      className="approval-impact"
      readerTitle={approval.title}
      readerSubtitle={approval.workspace_slug ?? undefined}
    />
  );

  const pauseNames = pauseUnresolvedNames(approval);
  const namesRemain = pauseNames.length > 0;

  const submitApproval = () => {
    if (approval.kind === "rework_pause" && namesRemain && !reworkActive) {
      setWaiveModalOpen(true);
      return;
    }
    onApprove(resolvePayload());
  };

  const submitRetry = () => {
    if (isSubmitting || retryLock.current) return;
    retryLock.current = true;
    onApprove({});
  };

  const submitRecheck = () => {
    const payload = resolvePayload();
    if (onRecheck) {
      onRecheck(payload);
      return;
    }
    onApprove(payload);
  };

  return (
    <div
      style={{
        border: "1px solid var(--bd)",
        borderRadius: 12,
        background: "var(--bg2)",
        marginBottom: 10,
        overflow: "hidden",
      }}
    >
      <div
        className={clamped ? "approval-card-body approval-card-body--clamped" : "approval-card-body"}
        style={clamped ? { maxHeight: COLLAPSED_BODY_MAX_HEIGHT } : undefined}
      >
      <div ref={bodyRef} style={{ padding: 12 }}>
        <div
          ref={titleRef}
          tabIndex={focusTitle ? -1 : undefined}
          style={{ fontWeight: 600, marginBottom: 8 }}
        >
          {approval.title}
          {approval.merged_later ? (
            <>
              {" "}
              <StatusChip tone="done" label="Merged later" title="This PR merged through the queue after it stopped" />
            </>
          ) : null}
        </div>
        <div style={{ fontSize: "var(--fs-micro)", color: "var(--txl)", marginBottom: 8 }}>
          {/* Gate titles name the stage, not the ticket, so a batch of tickets
              parked at one gate read as the same card repeated. */}
          {approval.ticket_external_id && <span>{approval.ticket_external_id} · </span>}
          {approval.stage_name}
          {approval.kind === "workflow_gate" &&
            categoryLabels.map((label) => (
              <span key={label} role="status" aria-label={label}>
                {" "}
                · {label}
              </span>
            ))}
          {approval.kind === "rework_pause" && <span> · rework loop paused</span>}
          {approval.kind === "block_decision" && (
            <span> · decision needed; answering reruns the stage</span>
          )}
          {approval.kind === "cli_permission" && approval.cli_adapter && (
            <span> · {approval.cli_adapter} permission</span>
          )}
          {isQuestion && approval.cli_adapter && <span> · {approval.cli_adapter} question</span>}
          {showWorkspace && !compact && approval.workspace_slug && (
            <span> · {approval.workspace_slug}</span>
          )}
        </div>
        {/* A stage gate is what the review page walks: there the build is one
            click away, with the criteria and the agent's captures beside it. */}
        {onOpenReview && approval.kind === "workflow_gate" && approval.ticket_id && (
          <div style={{ marginBottom: 8 }}>
            <Button variant="primary" compact onClick={onOpenReview}>
              {approval.stage_key === "playtest" ? "Playtest" : "Open in Review"}
            </Button>
          </div>
        )}
        {isExitActionGate ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 8 }}>
            {humanRequired.map((action) => (
              <div key={action.action_key} style={{ fontSize: "var(--fs-small)", color: "var(--txm)" }}>
                <div style={{ fontWeight: 600, color: "var(--tx)", marginBottom: 2 }}>
                  {action.action_label}
                </div>
                <div>{action.reason}</div>
              </div>
            ))}
          </div>
        ) : null}
        {/* Narrative impact remains available under structured actions when both exist. */}
        {!isExitActionGate || (impactText ?? approval.impact) ? (
          clampBrief ? <ClampedBrief resetKey={approval.id}>{impactMarkdown}</ClampedBrief> : impactMarkdown
        ) : null}

        {isHumanAction && approval.prepared_action && (
          <PreparedActionPanel
            approvalId={approval.id}
            action={approval.prepared_action}
            findings={approval.checklist ?? []}
            onDone={onInspect}
          />
        )}

        {/* The server sends a kit only where a person judges the work: a gate,
            a decision question, a handover. A permission prompt never has one. */}
        <ApprovalReviewShots ticketId={approval.ticket_id} kit={approval.review_kit} />

        {!!checklist.length && (
          <div className="approval-checklist">
            <div style={{ fontSize: "var(--fs-micro)", fontWeight: 700, color: "var(--ac2)" }}>
              {approval.review_kit?.steps.length
                ? "What to judge, from the review (notes only, not required to approve)"
                : "Testing checklist (notes only, not required to approve)"}
            </div>
            {checklist.map((item, idx) => (
              <label
                key={idx}
                style={{
                  display: "flex",
                  gap: 8,
                  alignItems: "flex-start",
                  fontSize: "var(--fs-small)",
                  color: checkedItems[idx] ? "var(--txl)" : "var(--txm)",
                  cursor: "pointer",
                }}
              >
                <input
                  type="checkbox"
                  checked={!!checkedItems[idx]}
                  onChange={() =>
                    setCheckedItems((prev) => ({ ...prev, [idx]: !prev[idx] }))
                  }
                  style={{ marginTop: 2 }}
                />
                <span className="approval-checklist-item">
                  <span
                    className={
                      item.length > LONG_CHECKLIST_ITEM_CHARS && !openItems[idx]
                        ? "approval-checklist-text approval-checklist-text--clamped"
                        : "approval-checklist-text"
                    }
                    style={{ textDecoration: checkedItems[idx] ? "line-through" : "none" }}
                  >
                    {item}
                  </span>
                  {item.length > LONG_CHECKLIST_ITEM_CHARS ? (
                    <Button
                      variant="plain"
                      className="approval-inline-toggle"
                      aria-expanded={!!openItems[idx]}
                      onClick={(event) => {
                        // Inside the item's <label>: without this the click also ticks the box.
                        event.preventDefault();
                        setOpenItems((prev) => ({ ...prev, [idx]: !prev[idx] }));
                      }}
                    >
                      {openItems[idx] ? "Show less" : "Show all"}
                    </Button>
                  ) : null}
                </span>
              </label>
            ))}
          </div>
        )}

        {isGate && routeOptions.length > 0 && (
          // Its own bordered block, and never inside the checklist: this box
          // changes what Approve does, while the checklist above is notes only.
          <div className={`approval-rework${reworkEnabled ? " approval-rework--on" : ""}`}>
            <div className="approval-rework-title">Routing · changes what Approve does</div>
            <label
              style={{
                display: "flex",
                gap: 8,
                alignItems: "flex-start",
                fontSize: "var(--fs-small)",
                color: "var(--txm)",
                cursor: "pointer",
              }}
            >
              <input
                type="checkbox"
                checked={reworkEnabled}
                disabled={isSubmitting}
                onChange={(e) => setReworkEnabled(e.target.checked)}
                style={{ marginTop: 2 }}
              />
              <span>
                <span style={{ fontWeight: 600 }}>Approve, then send back through the workflow</span>
                <div style={{ fontSize: "var(--fs-micro)", color: "var(--txl)", marginTop: 2 }}>
                  Sign off on the verification, but route the ticket to an earlier stage so
                  prototype fixes get rebuilt with proper code and tests.
                </div>
              </span>
            </label>
            {reworkEnabled && (
              <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingLeft: 22 }}>
                <Select
                  aria-label="Route back to stage"
                  value={reworkStageKey}
                  disabled={isSubmitting}
                  onChange={(e) => setReworkStageKey(e.target.value)}
                  style={{
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: "1px solid var(--bd)",
                    background: "var(--bg2)",
                    color: "var(--tx)",
                    fontSize: "var(--fs-small)",
                  }}
                >
                  <option value="">Route back to stage…</option>
                  {routeOptions.map((option) => (
                    <option key={option.key} value={option.key}>
                      {option.name}
                    </option>
                  ))}
                </Select>
                <Textarea
                  aria-label="What should be formalized?"
                  value={reworkNote}
                  disabled={isSubmitting}
                  onChange={(e) => setReworkNote(e.target.value)}
                  placeholder="What should be formalized? (e.g. prototype fixes made during the playtest)"
                  rows={2}
                  style={{
                    width: "100%",
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: "1px solid var(--bd)",
                    background: "var(--bg2)",
                    color: "var(--tx)",
                    fontSize: "var(--fs-small)",
                    resize: "vertical",
                  }}
                />
              </div>
            )}
          </div>
        )}

        {isQuestion && questions.length > 0 && (
          <div style={{ marginTop: 14, display: "flex", flexDirection: "column", gap: 14 }}>
            {assumption && <OperatorQuestionDetails meta={assumption} />}
            {questions.map((q) => (
              <div
                key={q.question}
                style={{
                  padding: 12,
                  borderRadius: 10,
                  border: "1px solid var(--bd)",
                  background: "var(--bg3)",
                }}
              >
                {q.header && (
                  <div style={{ fontSize: "var(--fs-micro)", fontWeight: 700, color: "var(--ac2)", marginBottom: 6 }}>
                    {q.header}
                  </div>
                )}
                <div style={{ fontSize: "var(--fs-small)", fontWeight: 600, marginBottom: 10 }}>{q.question}</div>
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {q.options.map((option) => {
                    const selected = q.multiSelect
                      ? ((answers[q.question] as string[] | undefined) ?? []).includes(option.label)
                      : answers[q.question] === option.label;
                    return (
                      <label
                        key={option.label}
                        style={{
                          display: "flex",
                          gap: 10,
                          alignItems: "flex-start",
                          padding: "8px 10px",
                          borderRadius: 8,
                          border: `1px solid ${selected ? "rgba(96,165,250,.45)" : "var(--bd)"}`,
                          background: selected ? "rgba(96,165,250,.08)" : "var(--bg2)",
                          cursor: "pointer",
                        }}
                      >
                        <input
                          type={q.multiSelect ? "checkbox" : "radio"}
                          name={q.question}
                          checked={selected}
                          onChange={() => {
                            if (q.multiSelect) {
                              const current = ((answers[q.question] as string[] | undefined) ?? []).slice();
                              const idx = current.indexOf(option.label);
                              if (idx >= 0) current.splice(idx, 1);
                              else current.push(option.label);
                              setAnswers((prev) => ({ ...prev, [q.question]: current }));
                            } else {
                              setAnswers((prev) => ({ ...prev, [q.question]: option.label }));
                              setCustomText((prev) => ({ ...prev, [q.question]: "" }));
                            }
                          }}
                          style={{ marginTop: 3 }}
                        />
                        <span>
                          <div style={{ fontSize: "var(--fs-small)", fontWeight: 600 }}>{option.label}</div>
                          {option.description && (
                            <div style={{ fontSize: "var(--fs-micro)", color: "var(--txm)", marginTop: 3 }}>{option.description}</div>
                          )}
                        </span>
                      </label>
                    );
                  })}
                </div>
                <Input
                  type="text"
                  aria-label={`Custom answer: ${q.question}`}
                  placeholder="Or type a custom answer…"
                  value={customText[q.question] ?? ""}
                  onChange={(e) => {
                    const value = e.target.value;
                    setCustomText((prev) => ({ ...prev, [q.question]: value }));
                    if (value.trim()) {
                      setAnswers((prev) => ({ ...prev, [q.question]: value }));
                    }
                  }}
                  style={{
                    marginTop: 10,
                    width: "100%",
                    padding: "8px 10px",
                    borderRadius: 8,
                    border: "1px solid var(--bd)",
                    background: "var(--bg2)",
                    color: "var(--tx)",
                    fontSize: "var(--fs-small)",
                  }}
                />
              </div>
            ))}
            <OperatorWords
              value={freeformResponse}
              onChange={setFreeformResponse}
              required={pickNeedsWords}
              sentWithChoice={approval.kind !== "cli_question"}
            />
          </div>
        )}

        {isPermission && approval.tool_name && (
          <>
            <PermissionDetails toolName={approval.tool_name} toolInputJson={approval.tool_input_json} />
            <div className="permission-allow-scopes">
              <div className="permission-allow-scopes-title">Remember this approval</div>
              {approval.workspace_slug && (
                <label className="permission-always-allow">
                  <input
                    type="checkbox"
                    checked={alwaysAllowWorkspace}
                    disabled={isSubmitting}
                    onChange={(e) => setAlwaysAllowWorkspace(e.target.checked)}
                  />
                  <span>
                    Always allow in workspace <strong>{approval.workspace_slug}</strong>
                  </span>
                </label>
              )}
              {(approval.ticket_external_id || approval.ticket_id) && (
                <label className="permission-always-allow">
                  <input
                    type="checkbox"
                    checked={allowForTicket}
                    disabled={isSubmitting}
                    onChange={(e) => setAllowForTicket(e.target.checked)}
                  />
                  <span>
                    Always allow for ticket{" "}
                    <strong>{approval.ticket_external_id || approval.ticket_id}</strong>
                  </span>
                </label>
              )}
              {approval.stage_name && (
                <label className="permission-always-allow">
                  <input
                    type="checkbox"
                    checked={allowForStage}
                    disabled={isSubmitting}
                    onChange={(e) => setAllowForStage(e.target.checked)}
                  />
                  <span>
                    Always allow for stage <strong>{approval.stage_name}</strong>
                  </span>
                </label>
              )}
            </div>
          </>
        )}
      </div>
      </div>
      {clamped && onExpand && (
        <button
          type="button"
          className="approval-card-expand"
          onClick={onExpand}
          aria-label={`Show the full approval “${approval.title}”`}
        >
          Show full details
        </button>
      )}
      {isGate && <BringInChangesButton workspaceSlug={approval.workspace_slug} />}
      <div style={{ display: "flex", borderTop: "1px solid var(--bd)" }}>
        {approval.self_closing ? (
          // A publish card: Approve and Reject are refused until the base holds
          // the work, when the sweep closes it. Dismiss always closes it; the
          // server files a fresh card if the next publish fails too.
          <div style={{ display: "flex", flexDirection: "column", width: "100%" }}>
            <p role="note" style={{ margin: 0, padding: "8px 12px", fontSize: "var(--fs-small)", color: "var(--txm)" }}>
              This closes by itself once the base holds the work. To publish now, run the command above.
              Dismissing it loses nothing: if the work is still unpublished, the next attempt files a new card.
            </p>
            <Button
              variant="secondary"
              style={{ flex: 1, borderRadius: 0 }}
              disabled={isSubmitting}
              aria-haspopup={requestIgnore && ignoreConfirms ? "dialog" : undefined}
              aria-expanded={requestIgnore && ignoreConfirms ? ignoreModalOpen : undefined}
              onClick={requestIgnore ?? (() => onReject())}
            >
              Dismiss
            </Button>
          </div>
        ) : approval.ignore_only ? (
          // A stopped merge-queue entry: nothing acts on Approve or Reject, and
          // its retry is the command the card shows. Inspect, where the surface
          // has it, still follows. Without an Ignore flow on this surface,
          // Reject is the close, as on a close-only card.
          <Button
            variant="secondary"
            style={{ flex: 1, borderRadius: 0 }}
            disabled={isSubmitting}
            aria-haspopup={requestIgnore && ignoreConfirms ? "dialog" : undefined}
            aria-expanded={requestIgnore && ignoreConfirms ? ignoreModalOpen : undefined}
            onClick={requestIgnore ?? (() => onReject())}
          >
            Ignore
          </Button>
        ) : approval.close_only ? (
          <CloseOnlyActions
            approval={approval}
            isSubmitting={isSubmitting}
            dismissOpensDialog={Boolean(onIgnore) && ignoreConfirms}
            dismissDialogOpen={ignoreModalOpen}
            // Without an Ignore flow on this surface, Reject is the close: on a
            // card nothing acts on, it only closes it, which is what Dismiss says.
            onDismiss={requestIgnore ?? (() => onReject())}
          />
        ) : (
        <>
        {isQuestion ? (
          // A clamped card hides the options, so answering has to happen where
          // they are visible rather than behind a permanently disabled button.
          clamped && onExpand ? (
            <button
              type="button"
              className="btn-secondary"
              style={{ flex: 1, borderRadius: 0 }}
              disabled={isSubmitting}
              onClick={onExpand}
            >
              Answer in full view
            </button>
          ) : (
            <Button
              variant="secondary"
              style={{ flex: 1, borderRadius: 0, color: "var(--grl)" }}
              disabled={!canSubmit || isSubmitting}
              onClick={submitAnswers}
            >
              {assumption
                ? isOverride(assumption, answers, customText, freeformResponse)
                  ? "Override & send back"
                  : "Confirm"
                : "Submit answers"}
            </Button>
          )
        ) : showRecheckPrimary ? (
          <button
            type="button"
            className="btn-secondary"
            style={{ flex: 1, borderRadius: 0, color: "var(--ac2)" }}
            disabled={!canSubmit || isSubmitting}
            onClick={submitRecheck}
          >
            Re-check
          </button>
        ) : showApprove ? (
          <button
            type="button"
            className="btn-secondary"
            style={{ flex: 1, borderRadius: 0, color: "var(--grl)" }}
            disabled={!canSubmit || isSubmitting}
            onClick={submitApproval}
          >
            {isPermission
              ? "Allow"
              : isPark
                ? "Run anyway"
                : reworkActive
                  ? "Approve & route back"
                  : "Approve"}
          </button>
        ) : null}
        {namesRemain ? (
          <Button
            variant="secondary"
            style={{ flex: 1, borderRadius: 0 }}
            disabled={isSubmitting}
            onClick={submitRetry}
          >
            Retry without waiving
          </Button>
        ) : null}
        {/* An operator question is confirmed or overridden; Ignore closes one unanswered. */}
        {!isOperatorQuestion && (
          <Button
            variant="secondary"
            style={{ flex: 1, borderRadius: 0, color: "var(--rdl)" }}
            disabled={isSubmitting}
            onClick={isGate ? () => setRejectModalOpen(true) : () => onReject()}
          >
            {isQuestion ? "Decline" : isPermission ? "Deny" : isPark ? parkRejectLabel(approval) : "Reject"}
          </Button>
        )}
        {requestIgnore && (
          <Button
            variant="secondary"
            style={{ flex: 1, borderRadius: 0 }}
            disabled={isSubmitting}
            aria-haspopup={ignoreConfirms ? "dialog" : undefined}
            aria-expanded={ignoreConfirms ? ignoreModalOpen : undefined}
            onClick={requestIgnore}
          >
            Ignore
          </Button>
        )}
        </>
        )}
        {!compact && onInspect && (
          <button type="button" className="btn-secondary" style={{ flex: 1, borderRadius: 0 }} onClick={onInspect}>
            {inspectLabel}
          </button>
        )}
      </div>
      {/* Portaled: a card lives inside the inbox drawer, whose z-index is a
          stacking context the dialog cannot paint above, so it drew beneath
          the drawer's own cards. */}
      {createPortal(
        <>
          {onIgnore && (
            <IgnoreApprovalModal
              open={ignoreModalOpen}
              approval={approval}
              hasDuplicate={hasDuplicate}
              isSubmitting={isSubmitting}
              onClose={() => setIgnoreModalOpen(false)}
              // Left open while it submits: success removes the card (and this with
              // it); a refusal keeps the reason typed, beside the error toast.
              onConfirm={onIgnore}
            />
          )}
          {isGate && (
            <RejectApprovalModal
              open={rejectModalOpen}
              approval={approval}
              isSubmitting={isSubmitting}
              onClose={() => setRejectModalOpen(false)}
              onConfirm={(payload) => {
                setRejectModalOpen(false);
                onReject(payload);
              }}
            />
          )}
          {approval.kind === "rework_pause" && (
            <WaiveUnresolvedModal
              open={waiveModalOpen}
              names={pauseNames}
              isSubmitting={isSubmitting}
              onClose={() => setWaiveModalOpen(false)}
              onConfirm={(payload) => {
                onApprove({ response: payload.response });
              }}
            />
          )}
        </>,
        document.body,
      )}
    </div>
  );
}
