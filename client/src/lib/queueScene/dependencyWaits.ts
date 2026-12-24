/**
 * Dependency waits: one count-only queue over every workspace's waiting board
 * (spec R5.4).
 *
 * The unit is waits — dependency edges — not tickets: the board groups by
 * blocker, and a blocker's `held_count` is how many open tickets wait on it, so
 * one dependent waiting on two blockers is two waits. Only `prerequisite` rows
 * count: a ticket blocked on tickets is already a dependent inside some
 * blocker's count, and questions are the inbox's. A workspace whose board could
 * not be read is named in `partial` and never turns this queue empty.
 */

import type { WaitingRow } from "../../api/waitingApi";
import {
  compareText,
  computedQueue,
  NOT_READ_YET,
  unavailableQueue,
  ageSinceMs,
  type QueueIdentity,
  type ReadMeta,
} from "./sourceRead";
import { DEPENDENCY_ITEMS_SHOWN, MEASURED_PEAKS } from "./thresholds";
import type { DrawableQueue, QueueItem, WorkspaceWaitingBoardRead } from "./types";

const IDENTITY: QueueIdentity = { id: "dependency-waits", label: "Dependency waits", source: "dependency_waits" };

function prerequisiteRows(reads: readonly WorkspaceWaitingBoardRead[]): WaitingRow[] {
  return reads.flatMap((read) =>
    read.data === undefined
      ? []
      : Object.values(read.data.groups).flatMap((rows) => rows.filter((row) => row.source === "prerequisite")),
  );
}

function blockerItem(row: WaitingRow): QueueItem {
  return {
    id: `blocker:${row.ticket.id}`,
    label: row.ticket.external_id || row.ticket.title,
    kind: "blocker",
    state: "blocked",
    ageSeconds: null,
    links: [{ kind: "ticket", ticketId: row.ticket.id, externalId: row.ticket.external_id || null }],
  };
}

function byHeldThenId(a: WaitingRow, b: WaitingRow): number {
  return (b.held_count ?? 0) - (a.held_count ?? 0) || compareText(a.ticket.external_id, b.ticket.external_id);
}

/** The oldest read among those given; null when any of their read times is unknown. */
function oldestReadAt(reads: readonly WorkspaceWaitingBoardRead[]): number | null {
  if (reads.length === 0 || reads.some((read) => read.readAt === null)) return null;
  return Math.min(...reads.map((read) => read.readAt as number));
}

function combinedMeta(reads: readonly WorkspaceWaitingBoardRead[], failedError: string | null, now: number): ReadMeta {
  const loaded = reads.filter((read) => read.data !== undefined);
  const readAt = oldestReadAt(loaded.length > 0 ? loaded : reads);
  const errors = [
    ...(failedError === null ? [] : [failedError]),
    ...loaded.flatMap((read) => (read.error === null ? [] : [`${read.workspaceSlug}: ${read.error}`])),
  ];
  return {
    readAt,
    readAgeSeconds: readAt === null ? null : ageSinceMs(readAt, now),
    stale: loaded.length > 0 && errors.length > 0,
    error: errors.length > 0 ? errors.join("; ") : null,
  };
}

export function dependencyWaitsQueue(reads: readonly WorkspaceWaitingBoardRead[], now: number): DrawableQueue {
  const partial = reads.filter((read) => read.data === undefined).map((read) => read.workspaceSlug);
  const failed = partial.length > 0 ? `failed: ${partial.join(", ")}` : null;
  const meta = combinedMeta(reads, failed, now);
  if (reads.length === 0) return unavailableQueue(IDENTITY, meta, NOT_READ_YET);
  const rows = prerequisiteRows(reads).sort(byHeldThenId);
  const depth = rows.reduce((sum, row) => sum + (row.held_count ?? 0), 0);
  if (failed !== null && depth === 0) return unavailableQueue(IDENTITY, meta, failed, partial);
  const items = rows.slice(0, DEPENDENCY_ITEMS_SHOWN).map(blockerItem);
  return computedQueue(
    IDENTITY,
    meta,
    {
      depth,
      held: null,
      capacity: null,
      peak: MEASURED_PEAKS.dependencyWaits,
      items,
      counted: depth > 0 ? items : [],
      head: items[0] ?? null,
      headReason: rows[0]?.text ?? "",
      retrying: false,
      full: false,
      itemsTruncated: rows.length - items.length,
    },
    partial,
  );
}
