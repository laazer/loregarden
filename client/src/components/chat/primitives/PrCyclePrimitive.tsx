import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useContext, useRef, useState } from "react";

import { mergeQueueApi, mergeQueueKeys } from "../../../api/mergeQueueApi";
import { describeError, toastActionFailed } from "../../../state/toastStore";
import { Button } from "../../ui/Button";
import { VineNode } from "../../vine/VineNode";
import { PrimitiveCard } from "./PrimitiveCard";
import { OverflowMenuItem } from "../../OverflowMenu";
import { planPrCycle, prCycleIsMoving, type PrCycleAction } from "./prCycle";
import { SupersededPrCycles } from "./prCycleThread";
import type { PrCyclePart, PrimitiveSubmit } from "./types";
import "./PrCyclePrimitive.css";

/** Each re-read is a `gh` call, so only while a stage is moving on its own. */
const MOVING_REFETCH_MS = 15_000;

function ActionButton({
  action,
  busy,
  repairSent,
  repairSending,
  canRepair,
  onRepair,
  onEnqueue,
}: {
  action: PrCycleAction;
  busy: boolean;
  repairSent: boolean;
  repairSending: boolean;
  canRepair: boolean;
  onRepair: (prompt: string) => void;
  onEnqueue: (prNumber: number) => void;
}) {
  if (action.kind === "repair") {
    return (
      <Button
        variant="primary"
        compact
        disabled={repairSent || repairSending || !canRepair}
        title={canRepair ? undefined : "Repair asks this thread's agent; open the card in its chat"}
        onClick={() => onRepair(action.prompt)}
      >
        {repairSent ? "Repair requested" : repairSending ? "Sending…" : "Repair"}
      </Button>
    );
  }
  if (action.kind === "enqueue") {
    return (
      <Button variant="primary" compact disabled={busy} onClick={() => onEnqueue(action.prNumber)}>
        {busy ? "Enqueuing…" : "Enqueue PR"}
      </Button>
    );
  }
  return (
    <Button variant="secondary" compact disabled>
      {action.label}
    </Button>
  );
}

/**
 * A branch from push to base: pre-push checks, PR checks, merge queue, with
 * one button for the next move (Repair, Enqueue PR, or disabled while it waits).
 *
 * An abandoned push collapses to its head and one line: a later card in the
 * thread names the same branch (that card says where the branch stands now),
 * or its PR was closed without merging. Show opens it; nothing is hidden.
 */
export function PrCyclePrimitive({
  part,
  onSubmit,
}: {
  part: PrCyclePart;
  onSubmit?: PrimitiveSubmit;
}) {
  const prNumber = part.pr_number ?? null;
  const qc = useQueryClient();
  const superseded = useContext(SupersededPrCycles).has(part);
  // Null until the operator opens or folds it; until then it follows the rule.
  const [shownByOperator, setShownByOperator] = useState<boolean | null>(null);
  const query = useQuery({
    queryKey: mergeQueueKeys.prCycle(part.workspace_slug, part.branch, prNumber),
    queryFn: () => mergeQueueApi.prCycle(part.workspace_slug, part.branch, prNumber),
    // A failed pre-push stops the cycle before the PR: no GitHub call to make.
    // A replaced card asks nothing of GitHub until someone opens it: a thread
    // that pushed one branch twenty times would otherwise make twenty calls.
    enabled: part.pre_push !== "failed" && (!superseded || shownByOperator === true),
    refetchInterval: (q) =>
      q.state.data && prCycleIsMoving(planPrCycle(part, q.state.data)) ? MOVING_REFETCH_MS : false,
  });
  // Keyed by the prompt: once the card moves to a different failure, Repair is offered again.
  // Set only once the thread accepted the message: a refused send left the card
  // saying "Repair requested" while nothing reached the agent.
  const [repairSentFor, setRepairSentFor] = useState<string | null>(null);
  const [repairSending, setRepairSending] = useState(false);
  // Held synchronously, like the enqueue guard below: one click is one message.
  const repairing = useRef(false);
  const repair = async (prompt: string) => {
    if (!onSubmit || repairing.current) return;
    repairing.current = true;
    try {
      const pending = onSubmit(prompt);
      // A host that returns nothing has sent it already; only a promise is in flight.
      if (pending !== undefined) {
        setRepairSending(true);
        await pending;
      }
      setRepairSentFor(prompt);
    } catch (error) {
      // Same title as the send mutation's own toast, so one failure is one toast.
      toastActionFailed("Send message", error);
    } finally {
      repairing.current = false;
      setRepairSending(false);
    }
  };
  // Set in the click, before React re-renders: `isPending` alone lets a fast
  // second click through, and a second admission is a second queue entry.
  const enqueueing = useRef(false);
  const enqueue = useMutation({
    meta: { errorTitle: "Enqueue PR" },
    mutationFn: (number: number) => mergeQueueApi.enqueuePullRequest(part.workspace_slug, number),
    onSettled: () => {
      enqueueing.current = false;
      void qc.invalidateQueries({ queryKey: mergeQueueKeys.all });
    },
  });

  const plan = planPrCycle(part, query.data);
  const read = query.data?.pull_request;
  const pr = read?.lookup === "found" ? read.pull_request : null;
  const readError = query.error
    ? `Couldn't read this branch's PR: ${describeError(query.error, "request failed")}`
    : read?.lookup === "failed"
      ? `GitHub didn't answer for this branch's PR: ${read.error}`
      : null;
  const repairSent = plan.action.kind === "repair" && repairSentFor === plan.action.prompt;
  const closed = pr?.state === "closed";
  const abandoned = superseded || closed;
  const collapsed = abandoned && shownByOperator !== true;
  const title = part.title ?? pr?.title ?? part.branch;
  const refLine = pr ? `#${pr.number} · ${part.branch} → ${pr.base}` : `${part.workspace_slug} · ${part.branch}`;

  if (collapsed) {
    return (
      <PrimitiveCard
        kind="pr_cycle"
        title={title}
        refLine={refLine}
        copyRef={part.branch}
        status={superseded ? { tone: "idle", label: "Superseded" } : plan.status}
        footerHint={
          superseded
            ? "A later push of this branch replaced this card"
            : `PR #${pr?.number} was closed without merging`
        }
        actions={
          <Button variant="secondary" compact aria-expanded={false} onClick={() => setShownByOperator(true)}>
            Show
          </Button>
        }
      />
    );
  }

  return (
    <PrimitiveCard
      kind="pr_cycle"
      title={title}
      refLine={refLine}
      copyRef={part.branch}
      menu={
        abandoned ? (
          <OverflowMenuItem onSelect={() => setShownByOperator(false)}>Collapse</OverflowMenuItem>
        ) : null
      }
      status={query.isLoading ? null : plan.status}
      loading={query.isLoading}
      skeletonLines={3}
      error={readError}
      footerHint={
        enqueue.isError ? (
          <span role="alert">{describeError(enqueue.error, "The queue refused the PR")}</span>
        ) : repairSent ? (
          "Sent to the agent in this thread"
        ) : (
          plan.action.hint
        )
      }
      actions={
        query.isLoading ? null : (
          <ActionButton
            action={plan.action}
            busy={enqueue.isPending}
            repairSent={repairSent}
            repairSending={repairSending}
            canRepair={Boolean(onSubmit)}
            onRepair={(prompt) => void repair(prompt)}
            onEnqueue={(number) => {
              if (enqueueing.current) return;
              enqueueing.current = true;
              enqueue.mutate(number);
            }}
          />
        )
      }
    >
      <ol className="lg-primitive-pr-cycle" aria-label="Way to the base">
        {/* ux-ok: planPrCycle always returns the same three stages; these are not fetched rows */}
        {plan.stages.map((stage, index) => (
          <li key={stage.key} data-mark={stage.mark}>
            <VineNode index={index} mark={stage.mark} last={index === plan.stages.length - 1} />
            <span className="lg-primitive-pr-cycle-label">{stage.label}</span>
            {/* ux-ok: planPrCycle words every stage itself (`queueDetail`); the queue's raw detail never reaches it */}
            <span className="lg-primitive-pr-cycle-detail" title={stage.detail}>
              {stage.detail}
            </span>
          </li>
        ))}
      </ol>
    </PrimitiveCard>
  );
}
