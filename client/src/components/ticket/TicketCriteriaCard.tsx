import { useId } from "react";

import { TicketCriteriaList } from "./TicketCriteriaList";
import "./TicketCriteria.css";

/**
 * The page frame for a ticket's criteria: titled like the cards beside it in
 * the workflow column, which is also how it floats beside the ticket's chat.
 * Its body is the one the chat primitive renders.
 */
export function TicketCriteriaCard({ ticketId }: { ticketId: string }) {
  const headingId = useId();
  return (
    <section className="ticket-criteria-card" aria-labelledby={headingId}>
      <h2 id={headingId} className="ticket-criteria-card-title">
        Criteria
      </h2>
      <TicketCriteriaList ticketId={ticketId} />
    </section>
  );
}
