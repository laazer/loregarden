/**
 * A ticket tree Baxter proposed in this chat, for the operator to review and create.
 *
 * It answers "is this the tree I want filed, and what is wrong with it before I
 * create it?" and leads to one action, Create. The review table, the item modal
 * and the edge editor are the plan review surface Ticket Studio used
 * (`components/chat/plan/`); this card reads the plan by id, saves each edit as
 * it is made, and commits.
 *
 * States: loading is the card's skeleton; a failed first read is the card's
 * error line, a failed re-read the table's stale notice; a failed save or create
 * is a toast, and a create the server refused before creating anything also
 * shows its reasons inline, since they are a list a toast clamps. While a create
 * runs the table is read-only, the button counts items, and the plan is re-read
 * for the ledger so the count moves; a second press cannot fire. A created plan
 * shows what it created, and a replaced one says so, both with the table folded.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../../../api/client";
import { ticketPlanApi, ticketPlanKey, type TicketPlanView } from "../../../api/ticketPlanApi";
import type { TicketStudioCommitResult, TicketStudioDraftItem } from "../../../api/types";
import { usePolledReadFailure } from "../../../hooks/usePolledReadFailure";
import { ticketPath } from "../../../lib/appNavigation";
import { overCapCommitTitle } from "../../../lib/ticketPlanReview";
import { describeError, pushToast } from "../../../state/toastStore";
import { FinalizationConfirmation } from "../../FinalizationConfirmation";
import { TicketPlanItemModal } from "../plan/TicketPlanItemModal";
import { TicketPlanReview, type PlanCommitState } from "../plan/TicketPlanReview";
import { PrimitiveCard } from "./PrimitiveCard";
import type { TicketPlanPart } from "./types";

import "./TicketPlanPrimitive.css";

/** How often the plan is re-read while a create runs, for the ledger's counts. */
const COMMIT_POLL_MS = 1500;

const EMPTY_PLAN_COPY = "This plan has no items. Ask Baxter to propose it again.";

/** The workspaces the table groups and filters by: home first, then each one an item names. */
function workspacesInPlay(plan: TicketPlanView): string[] {
  return Array.from(
    new Set([plan.workspace_slug, ...plan.draft.map((item) => item.workspace_slug)]),
  ).filter((slug) => slug !== "");
}

function refLine(plan: TicketPlanView): string {
  const selected = plan.draft.filter((item) => item.selected).length;
  const parent = plan.parent_ticket_external_id ? ` · under ${plan.parent_ticket_external_id}` : "";
  return `${selected} of ${plan.draft.length} selected · ${plan.workspace_slug}${parent}`;
}

/**
 * The plan's tickets, linked. `extra` is what the commit added beyond the plan:
 * the integration-review child a milestone gets, which the result's count
 * includes and the plan's ledger does not.
 */
function CreatedTickets({ externalIds, extra = 0 }: { externalIds: string[]; extra?: number }) {
  if (externalIds.length === 0) return null;
  return (
    <>
      <ul className="plan-review-created" aria-label="Created tickets">
        {externalIds.map((externalId) => (
          <li key={externalId}>
            <Link to={ticketPath(externalId)}>{externalId}</Link>
          </li>
        ))}
      </ul>
      {extra > 0 ? (
        <p className="ticket-plan-status">
          {`Plus ${extra} integration review ${extra === 1 ? "ticket" : "tickets"} added under the plan's milestones.`}
        </p>
      ) : null}
    </>
  );
}

/** A created or replaced plan: one line, what it created, and the table folded away. */
function SettledPlan({ plan }: { plan: TicketPlanView }) {
  const created = Object.values(plan.commit_ledger.items ?? {});
  const line =
    plan.status === "committed"
      ? `Created ${created.length} ${created.length === 1 ? "ticket" : "tickets"}.`
      : "Replaced by a newer plan in this chat; nothing here was created.";
  return (
    <div className="ticket-plan-settled">
      <p className="ticket-plan-status" role="status">
        {line}
      </p>
      {plan.status === "committed" && <CreatedTickets externalIds={created} />}
      <details className="ticket-plan-fold">
        <summary>Show the {plan.draft.length} planned items</summary>
        <div className="ticket-plan-table">
          <TicketPlanReview
            items={plan.draft}
            documents={plan.documents}
            planWorkspaces={workspacesInPlay(plan)}
            commitState="done"
            ledger={plan.commit_ledger}
            sessionWorkspace={plan.workspace_slug}
            emptyCopy={EMPTY_PLAN_COPY}
            onToggleInclude={() => undefined}
            onOpenItem={() => undefined}
            onCommit={() => undefined}
          />
        </div>
      </details>
    </div>
  );
}

export function TicketPlanPrimitive({ part }: { part: TicketPlanPart }) {
  const qc = useQueryClient();
  const key = ticketPlanKey(part.plan_id);
  const [openRef, setOpenRef] = useState<string | null>(null);
  const [result, setResult] = useState<TicketStudioCommitResult | null>(null);

  const commit = useMutation({
    mutationFn: () => ticketPlanApi.commit(part.plan_id),
    onSuccess: (created) => setResult(created),
    onSettled: () => qc.invalidateQueries({ queryKey: key }),
  });

  const plan = useQuery({
    queryKey: key,
    queryFn: () => ticketPlanApi.get(part.plan_id),
    refetchInterval: commit.isPending ? COMMIT_POLL_MS : false,
  });
  const data = plan.data;
  const failure = usePolledReadFailure(plan, part.plan_id, data != null);

  const isDraft = data?.status === "draft";
  const workflows = useQuery({
    queryKey: ["studio-workflows"],
    queryFn: api.studioWorkflows,
    enabled: isDraft,
  });

  const saveDraft = useMutation({
    mutationFn: (items: TicketStudioDraftItem[]) => ticketPlanApi.updateDraft(part.plan_id, items),
    onSuccess: (saved) => qc.setQueryData(key, saved),
    onError: (error) => {
      pushToast({ tone: "error", title: describeError(error, "Your change to the plan was not saved") });
      void qc.invalidateQueries({ queryKey: key });
    },
  });

  const replaceItem = (next: TicketStudioDraftItem) => {
    if (!data) return;
    saveDraft.mutate(data.draft.map((item) => (item.ref === next.ref ? next : item)));
  };

  const createdSomething = Object.keys(data?.commit_ledger.items ?? {}).length > 0;
  const startCommit = () => {
    if (commit.isPending || saveDraft.isPending) return;
    commit.mutate();
  };
  // A create refused before it created anything: the server's reasons are the
  // whole story, and they are a list a toast would clamp, so they show inline.
  // A part-created plan is the review surface's half-commit region instead,
  // which toasts and offers Resume itself.
  const refusal =
    commit.isError && !createdSomething
      ? describeError(commit.error, "The plan could not be created")
      : null;

  const commitState: PlanCommitState = commit.isPending
    ? "pending"
    : commit.isError && createdSomething
      ? "error"
      : "idle";
  const selected = data?.draft.filter((item) => item.selected) ?? [];
  const commitBlockedReason = saveDraft.isPending
    ? "Saving your change to the plan…"
    : overCapCommitTitle(selected);
  const openItem = data?.draft.find((item) => item.ref === openRef) ?? null;

  return (
    <PrimitiveCard
      kind="ticket_plan"
      title={part.title ?? data?.title ?? "Ticket plan"}
      refLine={data ? refLine(data) : null}
      status={
        data?.status === "committed"
          ? { tone: "done", label: "Created" }
          : data?.status === "superseded"
            ? { tone: "idle", label: "Replaced" }
            : null
      }
      loading={plan.isLoading}
      skeletonLines={4}
      error={
        failure.blocking
          ? `Couldn't load this ticket plan: ${describeError(failure.blocking.error, "request failed")}`
          : null
      }
    >
      {data && result ? (
        <FinalizationConfirmation
          result={result}
          isLoading={false}
          error={null}
          onClose={() => setResult(null)}
        />
      ) : null}
      {data && result ? (
        <CreatedTickets
          externalIds={Object.values(data.commit_ledger.items ?? {})}
          extra={result.created_count - Object.keys(data.commit_ledger.items ?? {}).length}
        />
      ) : null}
      {data && !result && data.status !== "draft" ? <SettledPlan plan={data} /> : null}
      {data && !result && isDraft ? (
        <>
          {data.brief ? <p className="ticket-plan-brief">{data.brief}</p> : null}
          {refusal ? (
            <p className="ticket-plan-refusal" role="alert">
              {refusal}
            </p>
          ) : null}
          <div className="ticket-plan-table">
            <TicketPlanReview
              items={data.draft}
              documents={data.documents}
              planWorkspaces={workspacesInPlay(data)}
              commitState={commitState}
              ledger={data.commit_ledger}
              error={commitState === "error" ? commit.error : failure.stale?.error}
              sessionWorkspace={data.workspace_slug}
              emptyCopy={EMPTY_PLAN_COPY}
              commitBlockedReason={commitBlockedReason}
              onToggleInclude={(ref, include) =>
                saveDraft.mutate(
                  data.draft.map((item) => (item.ref === ref ? { ...item, selected: include } : item)),
                )
              }
              onOpenItem={setOpenRef}
              onCommit={startCommit}
              onResume={startCommit}
            />
          </div>
          <TicketPlanItemModal
            item={openItem}
            allItems={data.draft}
            workflowOptions={workflows.data ?? []}
            isOpen={openItem != null}
            planWorkspaces={data.plan_workspaces}
            readOnly={commit.isPending}
            onClose={() => setOpenRef(null)}
            onSave={replaceItem}
          />
        </>
      ) : null}
    </PrimitiveCard>
  );
}
