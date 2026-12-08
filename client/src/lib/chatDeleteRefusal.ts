import { ApiError } from "../api/http";

/** A thread's branch holding commits that neither the base nor any remote has. */
export interface UnpublishedChatCommits {
  branch: string;
  commits: number;
}

/** What a delete did: gone, or held for the operator's answer. */
export type ChatDeleteOutcome =
  | { deleted: true }
  | { deleted: false; unpublished: UnpublishedChatCommits };

/**
 * The delete endpoint's `unpublished_commits` 409, or null for any other error.
 *
 * The server's detail is `{error, message, branch, commits}`; anything that does
 * not match that shape is a real failure and stays one.
 */
export function unpublishedCommitsRefusal(error: unknown): UnpublishedChatCommits | null {
  // ts-org: allow-instanceof - narrowing the thrown value to read its structured detail
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const detail = error.detail as Record<string, unknown> | null | undefined;
  if (!detail || detail.error !== "unpublished_commits") return null;
  const { branch, commits } = detail;
  if (typeof branch !== "string" || typeof commits !== "number") return null;
  return { branch, commits };
}
