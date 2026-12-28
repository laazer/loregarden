import { request } from "./http";
import type { TicketDetail, TicketState } from "./types";

/** How a sibling claims a file: it has changed it, declared it mid-run, or planned it. */
export type PathClaimSource = "observed" | "declared" | "planned";

export interface SiblingClaim {
  ticket_id: string;
  external_id: string;
  title: string;
  state: TicketState;
  /** Either ticket already waits for the other, so they cannot run side by side. */
  ordered: boolean;
  /** Strongest claim first. */
  paths: { path: string; source: PathClaimSource }[];
}

/** Whether the sibling comparison answered, and if not, that it could not. */
export type ClaimOutcome = "found" | "empty" | "unavailable";

/** Why a claim was dropped, recorded at the branch that dropped it. */
export type ClaimDropReason =
  | "plan_names_no_files"
  | "plan_shape_unknown"
  | "plan_is_count_summary"
  | "plan_entry_names_no_path"
  | "plan_content_unreadable"
  | "run_paths_unreadable"
  | "sibling_enumeration_failed";

export interface SiblingClaimsView {
  /** How many files this ticket claims. Not the state signal: a 0 here can
   * arrive under `outcome: "unavailable"`, where nothing was comparable. */
  claimed_paths: number;
  /** Not-yet-ordered siblings first. */
  siblings: SiblingClaim[];
  /** Branch on this, never on `claimed_paths === 0`. */
  outcome: ClaimOutcome;
  /** Per-cause counts. A cause that did not fire is absent, never 0. */
  drops: Partial<Record<ClaimDropReason, number>>;
  /** `null` when the sibling enumeration failed; `0` when there are none.
   * Never coerce with `?? 0`: that turns the first into the second. */
  siblings_considered: number | null;
  siblings_contributing_no_claims: number | null;
}

/** Edges between tickets: blocking dependencies, and non-blocking relations.
 * Both sides return the refreshed TicketDetail so callers re-render from one
 * response instead of a write followed by a read. */
export const ticketEdgeApi = {
  /** Open siblings in this ticket's landing tree that claim the same files. */
  siblingClaims: (id: string) => request<SiblingClaimsView>(`/api/tickets/${id}/sibling_claims`),
  addDependency: (id: string, dependsOn: string) =>
    request<TicketDetail>(`/api/tickets/${id}/dependencies`, {
      method: "POST",
      body: JSON.stringify({ depends_on: dependsOn }),
    }),
  removeDependency: (id: string, dependsOnId: string) =>
    request<TicketDetail>(`/api/tickets/${id}/dependencies/${dependsOnId}`, {
      method: "DELETE",
    }),
  addRelation: (id: string, relatedTo: string) =>
    request<TicketDetail>(`/api/tickets/${id}/relations`, {
      method: "POST",
      body: JSON.stringify({ related_to: relatedTo }),
    }),
  removeRelation: (id: string, relatedId: string) =>
    request<TicketDetail>(`/api/tickets/${id}/relations/${relatedId}`, {
      method: "DELETE",
    }),
};
