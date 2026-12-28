/** Lanes: one queue per execution slot (spec R5.1). */

import type { ActiveRun, LaneAttentionEntry, LaneEntry, QueueLane } from "../queueSocket";
import {
  ageSinceIso,
  computedQueue,
  emptyQueue,
  promoteOverdue,
  readMeta,
  unavailableQueue,
  unavailableReasonOf,
  wholeSeconds,
  type QueueIdentity,
} from "./sourceRead";
import { FULL_AT_FREE_SLOTS, MEASURED_PEAKS } from "./thresholds";
import type { DrawableQueue, ItemLink, ItemState, QueueItem, SourceRead } from "./types";

const LANES_IDENTITY: QueueIdentity = { id: "lanes", label: "Lanes", source: "lanes" };
const LANE_CAPACITY = 1;

/** `RunStatus` ∪ `OrchestrationRunStatus` ∪ `repairing`; anything else is unknown. */
const RUN_STATUS: Readonly<Record<string, ItemState>> = {
  running: "running",
  queued: "queued",
  awaiting_permission: "blocked",
  blocked: "blocked",
  repairing: "blocked",
  failed: "failed",
  cancelled: "failed",
  succeeded: "passed",
};

const ATTENTION_OUTCOME: Readonly<Record<string, ItemState>> = {
  blocked: "blocked",
  failed: "failed",
};

function ticketLinks(ticketId: string, externalId: string | null): ItemLink[] {
  if (!ticketId) return [{ kind: "none", reason: "no ticket id on the lane row" }];
  return [{ kind: "ticket", ticketId, externalId }];
}

function runItem(slot: number, run: ActiveRun): QueueItem {
  return {
    id: `lane:${slot}:run:${run.run_id}`,
    label: run.ticket_code ?? run.ticket_title ?? run.ticket_id,
    kind: "run",
    state: RUN_STATUS[run.status] ?? "unknown",
    ageSeconds: wholeSeconds(run.elapsed_seconds),
    links: ticketLinks(run.ticket_id, run.ticket_code ?? null),
  };
}

function entryAge(entry: LaneEntry, now: number): number | null {
  if (typeof entry.wait_seconds === "number") return wholeSeconds(entry.wait_seconds);
  return ageSinceIso(entry.queued_at, now);
}

function entryItem(slot: number, entry: LaneEntry, now: number): QueueItem {
  const ageSeconds = entryAge(entry, now);
  return {
    id: `lane:${slot}:entry:${entry.entry_id}`,
    label: entry.ticket_code ?? entry.ticket_title ?? entry.ticket_id,
    kind: "entry",
    state: promoteOverdue("queued", ageSeconds),
    ageSeconds,
    links: ticketLinks(entry.ticket_id, entry.ticket_code ?? null),
  };
}

function attentionItem(slot: number, entry: LaneAttentionEntry): QueueItem {
  return {
    id: `lane:${slot}:attention:${entry.entry_id}`,
    label: entry.ticket_external_id || entry.ticket_title || entry.ticket_id,
    kind: "attention",
    state: ATTENTION_OUTCOME[entry.outcome] ?? "unknown",
    ageSeconds: null,
    links: ticketLinks(entry.ticket_id, entry.ticket_external_id || null),
  };
}

function laneQueue(lane: QueueLane, read: SourceRead<readonly QueueLane[]>, now: number): DrawableQueue {
  const slot = lane.slot_number;
  const waiting = [...lane.waiting]
    .sort((a, b) => a.position - b.position)
    .map((entry) => entryItem(slot, entry, now));
  const running = lane.running ? [runItem(slot, lane.running)] : [];
  const attention = (lane.attention ?? []).map((entry) => attentionItem(slot, entry));
  const held = lane.running ? 1 : 0;
  const runningLabel = lane.running ? lane.running.ticket_code ?? lane.running.ticket_id : null;
  return computedQueue({ id: `lane:${slot}`, label: `Lane ${slot}`, source: "lanes" }, readMeta(read, now), {
    depth: waiting.length,
    held,
    capacity: LANE_CAPACITY,
    peak: MEASURED_PEAKS.laneWaiting,
    items: [...running, ...waiting, ...attention],
    counted: waiting,
    head: waiting[0] ?? null,
    headReason: runningLabel === null ? "lane free; not started yet" : `waiting for lane ${slot} (${runningLabel})`,
    retrying: lane.running?.status === "repairing",
    full: LANE_CAPACITY - held <= FULL_AT_FREE_SLOTS,
  });
}

export function laneQueues(read: SourceRead<readonly QueueLane[]>, now: number): DrawableQueue[] {
  const meta = readMeta(read, now);
  if (read.data === undefined) return [unavailableQueue(LANES_IDENTITY, meta, unavailableReasonOf(read))];
  if (read.data.length === 0) return [emptyQueue(LANES_IDENTITY, meta)];
  return [...read.data]
    .sort((a, b) => a.slot_number - b.slot_number)
    .map((lane) => laneQueue(lane, read, now));
}
