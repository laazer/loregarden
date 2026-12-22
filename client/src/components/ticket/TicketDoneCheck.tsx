import { useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import type { Delivery, TicketDetail } from "../../api/types";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { criteriaCounts, useTicketCriteria } from "./TicketCriteriaList";
import "./TicketCriteria.css";

function deliveryLine(delivery: Delivery | undefined): string {
  if (!delivery || delivery.state === "not_landed") return "Not landed yet";
  const base = delivery.base || "main";
  if (delivery.state === "on_base") return `On ${base} at ${delivery.on_base_sha.slice(0, 9)}`;
  const held = delivery.publish_failure ? ` Its publish failed: ${delivery.publish_failure}` : "";
  return `Landed on ${delivery.branch || "its branch"}, not on ${base} yet.${held}`;
}

/**
 * "Is this ticket finished, and if not, what is left?" Finished means its work
 * is on main and every criterion was answered for; state done alone is not.
 * The same check the ticket's triage thread is given (`ticket_done_check.py`),
 * read from the ticket and its criteria, in any frame.
 */
export function TicketDoneCheck({ ticketId }: { ticketId: string }) {
  const ticket = useQuery({
    queryKey: ["ticket", ticketId],
    queryFn: () => api.ticket(ticketId),
    enabled: Boolean(ticketId),
  });
  const criteria = useTicketCriteria(ticketId);

  if (ticket.isPending) return <p className="ticket-criteria-note">Checking where this ticket stands…</p>;
  if (ticket.isError) {
    return (
      <p className="ticket-criteria-warn" role="alert">
        {describeError(ticket.error, "the ticket did not load")}{" "}
        <Button variant="plain" className="ticket-criteria-link" onClick={() => void ticket.refetch()}>
          Retry
        </Button>
      </p>
    );
  }
  return <DoneCheckBody ticket={ticket.data} criteria={criteria} />;
}

function DoneCheckBody({
  ticket,
  criteria,
}: {
  ticket: TicketDetail;
  criteria: ReturnType<typeof useTicketCriteria>;
}) {
  const counts = criteria.data ? criteriaCounts(criteria.data.criteria) : null;
  const onBase = ticket.delivery?.state === "on_base";
  const finished = onBase && counts !== null && counts.unproven.length === 0;
  return (
    <div className="ticket-done">
      <p className="ticket-done-verdict" data-finished={finished}>
        {finished ? "Finished: on main, every criterion answered for" : "Not finished"}
      </p>
      <dl className="ticket-done-facts">
        <dt>Stage</dt>
        <dd>
          {ticket.workflow_stage_key || "—"} ({ticket.workflow_stage_status}) · {ticket.state}
        </dd>
        <dt>Delivery</dt>
        {/* A publish failure can run to a paragraph; the merge-queue and publish
            strips carry it whole, so here it is clamped with the rest on hover. */}
        <dd className="ticket-done-clamp" title={deliveryLine(ticket.delivery)}>
          {deliveryLine(ticket.delivery)}
        </dd>
        <dt>Criteria</dt>
        <dd>
          {criteria.isError
            ? "could not be read"
            : counts === null
              ? "reading…"
              : counts.total === 0
                ? "none written"
                : `${counts.answered} of ${counts.total} answered for${
                    counts.unproven.length ? `, ${counts.unproven.length} with no proof` : ""
                  }`}
        </dd>
        {ticket.child_count > 0 ? (
          <>
            <dt>Parts</dt>
            <dd>{ticket.child_count}; each must reach main</dd>
          </>
        ) : null}
      </dl>
    </div>
  );
}
