/**
 * What waits on a person in each workspace, counted the way that workspace's
 * dashboard counts it, so the Workspaces table and the page it opens agree.
 */

import type { Approval } from "../api/chatTypes";
import type { TicketSummary } from "../api/types";

export interface WaitingOnYou {
  approvals: number;
  blocked: number;
  parked: number;
}

/**
 * A stopped ticket someone has to act on. One blocked on other tickets is not:
 * opening it leaves nothing to do, and the ticket it waits on is the one to open.
 */
export function needsAction(ticket: TicketSummary): boolean {
  return ticket.state === "parked" || (ticket.state === "blocked" && ticket.blocked_on !== "tickets");
}

export function waitingTotal(waiting: WaitingOnYou | undefined): number {
  return waiting ? waiting.approvals + waiting.blocked + waiting.parked : 0;
}

/** Counts per workspace slug; a workspace with nothing waiting has no entry. */
export function waitingByWorkspace(approvals: Approval[], stuck: TicketSummary[]): Map<string, WaitingOnYou> {
  const counts = new Map<string, WaitingOnYou>();
  const add = (slug: string, kind: keyof WaitingOnYou) => {
    const entry = counts.get(slug) ?? { approvals: 0, blocked: 0, parked: 0 };
    entry[kind] += 1;
    counts.set(slug, entry);
  };
  for (const approval of approvals) add(approval.workspace_slug, "approvals");
  for (const ticket of stuck) {
    if (needsAction(ticket)) add(ticket.workspace_slug, ticket.state === "parked" ? "parked" : "blocked");
  }
  return counts;
}

/** "8 approvals · 3 blocked", in the order a person clears them. */
export function waitingDetail({ approvals, blocked, parked }: WaitingOnYou): string {
  return [
    approvals ? `${approvals} ${approvals === 1 ? "approval" : "approvals"}` : "",
    blocked ? `${blocked} blocked` : "",
    parked ? `${parked} parked` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
