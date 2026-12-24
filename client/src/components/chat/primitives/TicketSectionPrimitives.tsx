import { TicketCriteriaList } from "../../ticket/TicketCriteriaList";
import { TicketDoneCheck } from "../../ticket/TicketDoneCheck";
import { PrimitiveCard } from "./PrimitiveCard";
import { OpenTicketButton } from "./ResourceActionButton";
import type { TicketCriteriaPart, TicketDonePart } from "./types";

/**
 * Ticket sections in the chat frame: the same bodies the ticket page and its
 * chat's side cards render (`TicketCriteriaList`, `TicketDoneCheck`), so the
 * thread never shows a second, drifting copy of what the page shows.
 * Each body owns its loading, error and empty states.
 */
export function TicketCriteriaPrimitive({ part }: { part: TicketCriteriaPart }) {
  return (
    <PrimitiveCard
      title={part.title ? `Criteria · ${part.title}` : "Criteria"}
      kind="ticket_criteria"
      refLine={part.ticket_id}
      resourceAction={<OpenTicketButton ticketId={part.ticket_id} compact />}
    >
      <TicketCriteriaList ticketId={part.ticket_id} />
    </PrimitiveCard>
  );
}

export function TicketDonePrimitive({ part }: { part: TicketDonePart }) {
  return (
    <PrimitiveCard
      title={part.title ? `Done check · ${part.title}` : "Done check"}
      kind="ticket_done"
      refLine={part.ticket_id}
      resourceAction={<OpenTicketButton ticketId={part.ticket_id} compact />}
    >
      <TicketDoneCheck ticketId={part.ticket_id} />
    </PrimitiveCard>
  );
}
