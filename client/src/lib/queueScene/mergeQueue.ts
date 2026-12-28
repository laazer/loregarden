/**
 * The merge queue: one queue per workspace (spec R5.3).
 *
 * The overview carries each workspace's 10 latest finished entries beside the
 * live ones. Those are items only: they never change depth, held, head, oldest
 * age or state. CI checks are not here: they exist on `MergeQueueEntryDetail`,
 * not on the overview this reads.
 */

import type { MergeQueueEntry, MergeQueueOverview, MergeQueueView } from "../../api/mergeQueueApi";
import {
  ageSinceIso,
  compareText,
  computedQueue,
  emptyQueue,
  promoteOverdue,
  readMeta,
  unavailableQueue,
  unavailableReasonOf,
  type ReadMeta,
  type QueueIdentity,
} from "./sourceRead";
import { FULL_AT_FREE_SLOTS, MEASURED_PEAKS } from "./thresholds";
import type { DrawableQueue, ItemLink, ItemState, QueueItem, SourceRead } from "./types";

const MERGE_IDENTITY: QueueIdentity = { id: "merge", label: "Merge queue", source: "merge" };
const MERGE_CAPACITY = 1;
const RETRYING_AT_ATTEMPTS = 2;

type Phase = "queued" | "in_flight" | "finished" | "other";

const PHASE: Readonly<Record<string, Phase>> = {
  queued: "queued",
  staging: "in_flight",
  testing: "in_flight",
  merging: "in_flight",
  merged: "finished",
  failed: "finished",
  timed_out: "finished",
};

const FINISHED_STATE: Readonly<Record<string, ItemState>> = {
  merged: "passed",
  failed: "failed",
  timed_out: "failed",
};

const WAIT_REASON: Readonly<Record<string, string>> = {
  "": "next in line",
  behind: "behind the entry in flight",
  checks_unreported: "checks not reported yet",
  checks_running: "checks running",
  github_unreachable: "GitHub unreachable",
  base_moved: "base branch moved",
  conflict_artifact_open: "conflict open",
};

function phaseOf(entry: MergeQueueEntry): Phase {
  return PHASE[entry.state] ?? "other";
}

function entryLinks(entry: MergeQueueEntry): ItemLink[] {
  const links: ItemLink[] = [];
  if (entry.pr_number > 0) links.push({ kind: "pull_request", number: entry.pr_number, url: entry.pr_url });
  if (entry.ticket_id !== null) {
    links.push({ kind: "ticket", ticketId: entry.ticket_id, externalId: entry.ticket_external_id || null });
  }
  return links.length > 0 ? links : [{ kind: "none", reason: "no pull request and no ticket" }];
}

function entryState(entry: MergeQueueEntry, phase: Phase, ageSeconds: number | null): ItemState {
  if (phase === "queued") return promoteOverdue("queued", ageSeconds);
  if (phase === "in_flight") return "running";
  if (phase === "finished") return FINISHED_STATE[entry.state] ?? "unknown";
  return "unknown";
}

function entryItem(entry: MergeQueueEntry, now: number): QueueItem {
  const phase = phaseOf(entry);
  const live = phase === "queued" || phase === "in_flight";
  const ageSeconds = ageSinceIso(live ? entry.enqueued_at : entry.state_changed_at, now);
  return {
    id: `merge:${entry.id}`,
    label: entry.ticket_external_id || (entry.pr_number > 0 ? `#${entry.pr_number}` : entry.source_branch),
    kind: "merge",
    state: entryState(entry, phase, ageSeconds),
    ageSeconds,
    links: entryLinks(entry),
  };
}

function viewQueue(view: MergeQueueView, meta: ReadMeta, now: number): DrawableQueue {
  const entries = view.entries.filter((entry) => entry.state !== "withdrawn");
  const unfinished = entries.filter((e) => phaseOf(e) !== "finished").sort((a, b) => a.ahead - b.ahead);
  const finished = entries
    .filter((e) => phaseOf(e) === "finished")
    .sort((a, b) => Date.parse(b.state_changed_at) - Date.parse(a.state_changed_at));
  const queued = unfinished.filter((e) => phaseOf(e) === "queued");
  const held = unfinished.filter((e) => phaseOf(e) === "in_flight").length;
  const counted = queued.map((e) => entryItem(e, now));
  const head = queued[0];
  const slug = view.workspace_slug;
  return computedQueue({ id: `merge:${slug}`, label: `Merge queue — ${slug}`, source: "merge" }, meta, {
    depth: queued.length,
    held,
    capacity: MERGE_CAPACITY,
    peak: MEASURED_PEAKS.merge,
    items: [...unfinished, ...finished].map((e) => entryItem(e, now)),
    counted,
    head: counted[0] ?? null,
    headReason: head ? (WAIT_REASON[head.wait] ?? "unknown") : "",
    retrying: unfinished.some((e) => phaseOf(e) !== "other" && e.attempts >= RETRYING_AT_ATTEMPTS),
    full: MERGE_CAPACITY - held <= FULL_AT_FREE_SLOTS,
  });
}

export function mergeQueues(read: SourceRead<MergeQueueOverview>, now: number): DrawableQueue[] {
  const meta = readMeta(read, now);
  if (read.data === undefined) return [unavailableQueue(MERGE_IDENTITY, meta, unavailableReasonOf(read))];
  if (read.data.queues.length === 0) return [emptyQueue(MERGE_IDENTITY, meta)];
  return [...read.data.queues]
    .sort((a, b) => compareText(a.workspace_slug, b.workspace_slug))
    .map((view) => viewQueue(view, meta, now));
}
