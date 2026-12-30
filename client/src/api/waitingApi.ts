import { request } from "./http";

/** Mirrors `services/waiting_board.py`. */
export type WaitingGroup = "you" | "ticket" | "outside";
export type WaitSource = "wait" | "blocked" | "question" | "prerequisite";
export type WaitKind = "date" | "ticket" | "person" | "external";

export interface WaitTicketRef {
  id: string;
  external_id: string;
  title: string;
}

/** What GitHub last said of a pull request a ticket waits for. */
export type AwaitedPullRequestState = "not_opened" | "open" | "merged" | "closed" | "unreadable";

export interface AwaitedPullRequest {
  /** `owner/repo#91`, or `owner/repo@branch` while it was named before it was opened. */
  ref: string;
  /** Null until the CI poll first asks. */
  state: AwaitedPullRequestState | null;
  url: string | null;
  title: string | null;
  /** Why it could not be read, or what to know about it. */
  detail: string | null;
  checked_at: string | null;
}

export interface WaitDetail {
  id: string;
  kind: WaitKind;
  reason: string;
  /** The instant it wakes, ISO; null when it has no date. */
  wake_at: string | null;
  /** The bare `yyyy-mm-dd` it was given as, when it was given as one: that local day. */
  wake_on: string | null;
  waits_for: WaitTicketRef | null;
  /** The pull request whose merge ends this wait. */
  pull_request: AwaitedPullRequest | null;
  created_at: string;
  /** Its date has passed and the wake sweep has not woken it yet. */
  overdue: boolean;
}

export interface WaitingRow {
  /** Unique across the whole board. */
  key: string;
  source: WaitSource;
  ticket: WaitTicketRef;
  /** What it waits for, in a sentence. */
  text: string;
  /** Only on a parked ticket's own wait: the row the actions change. */
  wait?: WaitDetail;
  /** On a blocked ticket; null when nothing classified the block. */
  block_kind?: string | null;
  approval_id?: string;
  /** On a blocking ticket: how many open tickets wait for it. */
  held_count?: number;
}

export interface WaitingBoard {
  workspace: string;
  now: string;
  dated: WaitingRow[];
  overdue: number;
  groups: Record<WaitingGroup, WaitingRow[]>;
}

export function waitingBoardKey(slug: string) {
  return ["waiting-board", slug] as const;
}

export function fetchWaitingBoard(slug: string): Promise<WaitingBoard> {
  return request<WaitingBoard>(`/api/workspaces/${encodeURIComponent(slug)}/waiting`);
}

/** Wake the ticket now: back to the backlog, its wait settled as woken. Starts nothing. */
export function wakeWait(waitId: string): Promise<{ ticket_id: string; state: string }> {
  return request(`/api/waits/${encodeURIComponent(waitId)}/wake`, { method: "POST" });
}

/** The day a dated wait sits on, as the calendar reads it. */
export function waitDay(wait: WaitDetail): string | null {
  return wait.wake_on ?? wait.wake_at;
}
