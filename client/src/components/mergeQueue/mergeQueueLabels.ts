import type { MergeQueueEntry, MergeQueueState, MergeQueueStopReason, MergeQueueWait } from "../../api/mergeQueueApi";

/** The loop advances on the CI poll tick (120s); reading faster shows nothing new. */
export const QUEUE_REFETCH_MS = 30_000;

export const STATE_LABELS: Record<MergeQueueState, string> = {
  queued: "Queued",
  staging: "Staging",
  testing: "Testing",
  merging: "Merging",
  merged: "Merged",
  failed: "Failed",
  timed_out: "Timed out",
  withdrawn: "Withdrawn",
};

/** Why a live entry is not moving, in the operator's words. */
export const WAIT_LABELS: Record<MergeQueueWait, string> = {
  "": "",
  behind: "behind the head",
  checks_unreported: "waiting for required checks to start",
  checks_running: "waiting for required checks to finish",
  github_unreachable: "GitHub did not answer; retrying",
  base_moved: "the base moved; staging again",
  conflict_artifact_open: "conflicts with the base; resolve the bug ticket",
};

/** Why an entry stopped, in the few words a person scans for. */
const STOP_HEADLINES: Record<Exclude<MergeQueueStopReason, "">, string> = {
  conflict: "Conflicts with main",
  merge_undetermined: "Could not tell if it merges",
  base_fetch_failed: "Could not fetch main",
  attempts_exhausted: "Main kept moving under it",
  checks_timed_out: "Checks never finished",
  no_checks_to_verify: "No checks to verify it",
  checks_failed: "Checks failed",
  flaky_check_failed: "A flaky check kept failing",
  tree_mismatch: "GitHub's merge did not match what was tested",
  merge_refused: "GitHub refused the merge",
  merge_unanswered: "GitHub did not answer",
  merge_unconfirmed: "GitHub never confirmed the merge",
  landed_different_tree: "Main holds a tree nothing tested",
  closed_outside_queue: "Closed outside the queue",
};

/** Where an entry stands, in one line: its problem if it stopped, its wait if it is live. */
export function entryHeadline(entry: MergeQueueEntry): string {
  if (entry.stop_reason) return STOP_HEADLINES[entry.stop_reason];
  if (entry.state === "queued") return entry.ahead === 0 ? "Next in line" : `In line, ${entry.ahead} ahead`;
  if (isFinished(entry.state) || !entry.wait || entry.wait === "checks_running") return STATE_LABELS[entry.state];
  return `${STATE_LABELS[entry.state]}, ${WAIT_LABELS[entry.wait]}`;
}

export function isStopped(state: MergeQueueState): boolean {
  return state === "failed" || state === "timed_out" || state === "withdrawn";
}

export function isFinished(state: MergeQueueState): boolean {
  return state === "merged" || isStopped(state);
}

/** An entry's name: its ticket's title, else (a PR admitted by number) its branch. */
export function entryName(entry: MergeQueueEntry): string {
  return entry.ticket_title || entry.source_branch || `PR #${entry.pr_number}`;
}
