import { type Approval, type TicketDetail } from "../../api/client";
import {
  checklistCoversCriteria,
  hasHumanCriteria,
} from "../../utils/approvalCriteria";
import { formatApprovalResolveError } from "../../utils/approvalErrors";
import { navigateToReview, navigateToTicketTab } from "../../lib/useAppNavigation";
import { MarkdownContent } from "../chat/MarkdownContent";
import { Button } from "../ui/Button";
import { ApprovalHistoryList } from "./ApprovalHistoryList";
import { useResolveApproval, useTicketApprovals } from "../../hooks/useTicketApprovals";
import { ApprovalRow } from "./ApprovalRow";
import { AllClear, LoadFailed, NothingYet } from "../garden/GardenState";

/**
 * The human side of a ticket: what has to be true before sign-off, and the
 * approvals currently asking for it — at full width, so a long criteria list or
 * testing checklist is readable instead of clamped into the inbox rail.
 */
export function ApprovalsView({ ticket }: { ticket?: TicketDetail }) {
  const approvals = useTicketApprovals(ticket?.id);
  const resolveApproval = useResolveApproval();

  if (!ticket) {
    return <NothingYet title="No ticket selected" action={null} />;
  }

  const pending = approvals.data ?? [];
  const criteria = ticket.acceptance_criteria ?? [];
  const humanPending = pending.filter(hasHumanCriteria);
  const otherPending = pending.filter((a) => !hasHumanCriteria(a));
  // A gate whose checklist walks the criteria one by one already shows them, in
  // the form you can work through — listing them again above adds nothing.
  const checklistShowsCriteria = humanPending.some((approval) =>
    checklistCoversCriteria(approval.checklist ?? [], criteria),
  );

  const renderRow = (approval: Approval) => (
    <ApprovalRow
      key={approval.id}
      approval={approval}
      ticketId={ticket.id}
      criteria={criteria}
      isSubmitting={resolveApproval.isPending && resolveApproval.variables?.id === approval.id}
      onResolve={(action, payload) => resolveApproval.mutate({ id: approval.id, action, payload })}
      onOpenReview={() => navigateToReview(approval)}
    />
  );

  return (
    <div className="approvals-view">
      {resolveApproval.isError && (
        <div className="approvals-view-error" role="alert">
          {formatApprovalResolveError(resolveApproval.error)}
        </div>
      )}

      {approvals.isError ? (
        // Never the empty state: "nothing needs you" is a claim this view
        // cannot make when it failed to ask.
        <LoadFailed line what="This ticket’s approvals" error={approvals.error} onRetry={approvals.refetch} />
      ) : approvals.isLoading ? (
        <div className="approvals-view-note">Loading approvals…</div>
      ) : pending.length === 0 ? (
        <NothingWaiting ticket={ticket} />
      ) : null}

      {humanPending.length > 0 && (
        <section aria-label="Awaiting your sign-off">
          <div className="state-label">Awaiting your sign-off ({humanPending.length})</div>
          {humanPending.map(renderRow)}
        </section>
      )}

      {otherPending.length > 0 && (
        <section aria-label="Other pending approvals">
          <div className="state-label">Other pending approvals ({otherPending.length})</div>
          {otherPending.map(renderRow)}
        </section>
      )}

      <section aria-label="Past decisions">
        <div className="state-label">Past decisions</div>
        <ApprovalHistoryList ticketId={ticket.id} />
      </section>

      {/* Reference, not a task: on real tickets it runs to twenty items and
          several KB, so it stays folded behind its count until asked for. */}
      {!checklistShowsCriteria && (
        <details className="approvals-view-criteria-block">
          <summary className="approvals-view-criteria-summary">
            <span className="state-label">Acceptance criteria</span>
            <span className="approvals-view-count">{criteria.length}</span>
          </summary>
          {criteria.length ? (
            <ol className="approvals-view-criteria">
              {criteria.map((item, idx) => (
                <li key={idx}>
                  <MarkdownContent content={item} className="approvals-view-criterion" expandable={false} />
                </li>
              ))}
            </ol>
          ) : (
            <NothingYet line title="No acceptance criteria on this ticket" action={null} />
          )}
        </details>
      )}
    </div>
  );
}

/** Where the ticket is, in the words an operator would use for it. */
function whereItIs(ticket: TicketDetail): string {
  if (ticket.state === "done") return "This ticket is done.";
  if (ticket.state === "backlog") return "This ticket has not started.";
  const stage =
    ticket.stages.find((s) => s.status === "running") ??
    ticket.stages.find((s) => s.status === "blocked") ??
    ticket.stages.find((s) => s.status === "awaiting");
  if (!stage) return "";
  if (stage.status === "running") return `${stage.name} is running.`;
  if (stage.status === "blocked") return `${stage.name} is blocked.`;
  return `${stage.name} is waiting to continue.`;
}

/**
 * The empty state — the common one: 12 approvals are pending across 1,276
 * tickets. It says so plainly, says where the work is, and points at the one
 * place that explains a stall.
 */
function NothingWaiting({ ticket }: { ticket: TicketDetail }) {
  const where = whereItIs(ticket);
  return (
    <AllClear
      title="Nothing needs you right now"
      onward={
        <Button variant="secondary" onClick={() => navigateToTicketTab(ticket.id, "timeline")}>
          {where ? `${where.replace(/\.$/, "")}: open the Timeline` : "Open the Timeline"}
        </Button>
      }
    />
  );
}
