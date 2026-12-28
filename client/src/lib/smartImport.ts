/**
 * Smart import's hand-off to Baxter: the first message of the chat it opens.
 *
 * The parsed items ride along as a JSON attachment rather than in the message,
 * so the thread shows one readable request and the agent reads the whole list.
 */

import type { ImportedTicket } from "../api/types";

/** The attachment's name, which the message names so the agent knows what to read. */
export const SMART_IMPORT_FILE = "imported-tickets.json";

export function smartImportTitle(tickets: Pick<ImportedTicket, "title">[]): string {
  return tickets.length === 1 ? tickets[0].title : `Smart import (${tickets.length} tickets)`;
}

export function smartImportPrompt(ticketCount: number, fileCount: number): string {
  const items = ticketCount === 1 ? "1 work item" : `${ticketCount} work items`;
  const files = fileCount === 1 ? "1 file" : `${fileCount} files`;
  return (
    `I imported ${items} from ${files}; they are in the attached ${SMART_IMPORT_FILE}. ` +
    "Propose them as a ticket plan with loregarden_propose_ticket_plan so I can review, " +
    "edit and create them here: keep each item's title, description and acceptance " +
    "criteria, give each a short ref, set parents and dependencies where the items " +
    "name them, and ask me before dropping or merging any. Nothing is created until I " +
    "press Create."
  );
}
