/**
 * A chat's ticket plan: the tree Baxter proposed, read, edited and created from
 * the chat's `ticket_plan` card. Mirrors `services/tickets/ticket_plans.py`.
 *
 * Own module, like `mergeQueueApi`: the proposal is the agent's (an MCP tool),
 * so these three routes are the operator's whole side of it.
 */

import { request } from "./http";
import type {
  TicketStudioCommitLedger,
  TicketStudioCommitResult,
  TicketStudioDraftItem,
  TicketStudioPlanDocument,
} from "./types";

/** Mirrors `TicketPlanStatus`. */
export type TicketPlanStatus = "draft" | "committed" | "superseded";

/** Mirrors `TicketPlanView`. */
export interface TicketPlanView {
  id: string;
  chat_session_id: string;
  /** Where an item naming no workspace of its own is created. */
  workspace_slug: string;
  parent_ticket_id: string | null;
  parent_ticket_external_id: string;
  parent_ticket_title: string;
  title: string;
  brief: string;
  status: TicketPlanStatus;
  draft: TicketStudioDraftItem[];
  documents: TicketStudioPlanDocument[];
  /** Every workspace an item may be moved to, the home workspace first. */
  plan_workspaces: string[];
  /** Written per item and per edge as a commit lands them; read while one runs. */
  commit_ledger: TicketStudioCommitLedger;
}

export function ticketPlanKey(planId: string) {
  return ["ticket-plan", planId] as const;
}

const planPath = (planId: string) => `/api/ticket-plans/${encodeURIComponent(planId)}`;

export const ticketPlanApi = {
  get: (planId: string): Promise<TicketPlanView> => request<TicketPlanView>(planPath(planId)),
  updateDraft: (planId: string, items: TicketStudioDraftItem[]): Promise<TicketPlanView> =>
    request<TicketPlanView>(`${planPath(planId)}/draft`, {
      method: "PATCH",
      body: JSON.stringify({ items }),
    }),
  commit: (planId: string): Promise<TicketStudioCommitResult> =>
    request<TicketStudioCommitResult>(`${planPath(planId)}/commit`, { method: "POST" }),
};
