/**
 * The inbox: one queue of everything waiting on a person (spec R5.5). An
 * operator question is an item kind here, not a second queue.
 */

import type { Approval } from "../../api/chatTypes";
import {
  ageSinceIso,
  computedQueue,
  promoteOverdue,
  readMeta,
  unavailableQueue,
  unavailableReasonOf,
  type QueueIdentity,
} from "./sourceRead";
import { MEASURED_PEAKS } from "./thresholds";
import type { DrawableQueue, ItemLink, ItemState, QueueItem, SourceRead } from "./types";

const IDENTITY: QueueIdentity = { id: "inbox", label: "Inbox", source: "inbox" };

/** `ApprovalStatus` values that mean a person already answered. */
const RESOLVED = new Set(["approved", "rejected", "ignored"]);

function approvalLinks(approval: Approval): ItemLink[] {
  if (!approval.ticket_id) return [{ kind: "none", reason: "workspace card, no ticket" }];
  return [{ kind: "ticket", ticketId: approval.ticket_id, externalId: approval.ticket_external_id || null }];
}

function approvalItem(approval: Approval, now: number): QueueItem {
  const ageSeconds = ageSinceIso(approval.created_at, now);
  const pending = approval.status === undefined || approval.status === "pending";
  const state: ItemState = pending ? promoteOverdue("queued", ageSeconds) : "unknown";
  return {
    id: `approval:${approval.id}`,
    label: approval.title,
    kind: approval.kind,
    state,
    ageSeconds,
    links: approvalLinks(approval),
  };
}

/** The item with the greatest known age; with none known, the first in input order. */
function oldestFirst(items: readonly QueueItem[]): QueueItem | null {
  let head: QueueItem | null = null;
  for (const item of items) {
    if (item.ageSeconds !== null && (head?.ageSeconds ?? -1) < item.ageSeconds) head = item;
  }
  return head ?? items[0] ?? null;
}

export function inboxQueue(read: SourceRead<readonly Approval[]>, now: number): DrawableQueue {
  const meta = readMeta(read, now);
  if (read.data === undefined) return unavailableQueue(IDENTITY, meta, unavailableReasonOf(read));
  const items = read.data
    .filter((approval) => approval.status === undefined || !RESOLVED.has(approval.status))
    .map((approval) => approvalItem(approval, now));
  const head = oldestFirst(items);
  return computedQueue(IDENTITY, meta, {
    depth: items.length,
    held: null,
    capacity: null,
    peak: MEASURED_PEAKS.approvals,
    items,
    counted: items,
    head,
    headReason: head ? `awaiting a person (${head.kind})` : "",
    retrying: false,
    full: false,
  });
}
