import { request } from "./http";
import type { ReviewCriterion } from "./reviewApi";

/** Mirrors `TicketCriteria` in `services/criterion_review.py`. */
export interface TicketCriteria {
  criteria: ReviewCriterion[];
}

/** One cache entry per ticket, shared by the page, the chat's side card and its primitive. */
export const ticketCriteriaKey = (ticketId: string) => ["ticket-criteria", ticketId] as const;

export const ticketCriteriaApi = {
  /** Each acceptance criterion with how it was answered for: met, delegated, a person's, or unproven. */
  ticketCriteria: (ticketId: string): Promise<TicketCriteria> =>
    request<TicketCriteria>(`/api/tickets/${encodeURIComponent(ticketId)}/criteria`),
};
