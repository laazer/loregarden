/**
 * What every queue adapter shares: ages, read freshness, the unavailable shape,
 * and the one state precedence (spec R3, R4, R5.6).
 */

import {
  GROWING_HEAD_WAIT_SECONDS,
  OVERDUE_ITEM_WAIT_SECONDS,
  STALLED_HEAD_WAIT_SECONDS,
} from "./thresholds";
import type {
  DrawableQueue,
  ItemState,
  QueueHead,
  QueueItem,
  QueueSource,
  QueueState,
  SourceRead,
} from "./types";

export const NOT_READ_YET = "not read yet";

export interface QueueIdentity {
  readonly id: string;
  readonly label: string;
  readonly source: QueueSource;
}

export interface ReadMeta {
  readonly readAt: number | null;
  readonly readAgeSeconds: number | null;
  readonly stale: boolean;
  readonly error: string | null;
}

/** What an adapter computed from loaded data; the state follows from it. */
export interface QueueCounts {
  readonly depth: number;
  readonly held: number | null;
  readonly capacity: number | null;
  readonly peak: number;
  readonly items: readonly QueueItem[];
  /** The items `depth` counts, for the oldest age. */
  readonly counted: readonly QueueItem[];
  readonly head: QueueItem | null;
  readonly headReason: string;
  readonly retrying: boolean;
  readonly full: boolean;
  readonly itemsTruncated?: number;
}

/** Whole seconds, clamped at 0 so a clock skew never reads as a negative age. */
export function wholeSeconds(seconds: number): number {
  return Math.max(0, Math.floor(seconds));
}

export function ageSinceMs(thenMs: number, now: number): number {
  return wholeSeconds((now - thenMs) / 1000);
}

/** Code-unit order: the same on every machine, unlike `localeCompare`. */
export function compareText(a: string, b: string): number {
  if (a === b) return 0;
  return a < b ? -1 : 1;
}

/** Null when the timestamp is missing or unparseable: unknown, never 0. */
export function ageSinceIso(iso: string | null | undefined, now: number): number | null {
  if (!iso) return null;
  const at = Date.parse(iso);
  return Number.isNaN(at) ? null : ageSinceMs(at, now);
}

export function readMeta<T>(read: SourceRead<T>, now: number): ReadMeta {
  return {
    readAt: read.readAt,
    readAgeSeconds: read.readAt === null ? null : ageSinceMs(read.readAt, now),
    stale: read.data !== undefined && read.error !== null,
    error: read.error,
  };
}

export function unavailableReasonOf<T>(read: SourceRead<T>): string {
  return read.error ?? NOT_READ_YET;
}

/** A waiting item becomes overdue at `OVERDUE_ITEM_WAIT_SECONDS`; no other state does. */
export function promoteOverdue(state: ItemState, ageSeconds: number | null): ItemState {
  switch (state) {
    case "queued":
      return ageSeconds !== null && ageSeconds >= OVERDUE_ITEM_WAIT_SECONDS ? "overdue" : "queued";
    case "running":
    case "blocked":
    case "failed":
    case "passed":
    case "expedited":
    case "overdue":
    case "unknown":
      return state;
    default: {
      const unreachable: never = state;
      return unreachable;
    }
  }
}

/** Spec R4: first match wins. An unknown head age is not old. */
export function resolveQueueState(counts: QueueCounts): QueueState {
  const headAge = counts.head?.ageSeconds ?? null;
  if (counts.depth > counts.peak) return "overflowing";
  if (headAge !== null && headAge >= STALLED_HEAD_WAIT_SECONDS) return "stalled";
  if (counts.retrying) return "retrying";
  if (counts.full) return "full";
  if (headAge !== null && headAge >= GROWING_HEAD_WAIT_SECONDS) return "growing";
  if (counts.depth === 0 && (counts.held === 0 || counts.held === null)) return "empty";
  return "normal";
}

/** Spec R5.6: null when nothing waits or any waiting item's age is unknown. */
export function oldestAge(counted: readonly QueueItem[]): number | null {
  if (counted.length === 0) return null;
  let oldest = 0;
  for (const item of counted) {
    if (item.ageSeconds === null) return null;
    oldest = Math.max(oldest, item.ageSeconds);
  }
  return oldest;
}

export function unavailableQueue(
  identity: QueueIdentity,
  meta: ReadMeta,
  reason: string,
  partial: readonly string[] = [],
): DrawableQueue {
  return {
    ...identity,
    depth: null,
    held: null,
    capacity: null,
    state: "unavailable",
    head: null,
    oldestAgeSeconds: null,
    items: [],
    itemsTruncated: 0,
    ...meta,
    unavailableReason: reason,
    partial,
  };
}

export function computedQueue(
  identity: QueueIdentity,
  meta: ReadMeta,
  counts: QueueCounts,
  partial: readonly string[] = [],
): DrawableQueue {
  const head: QueueHead | null = counts.head
    ? { itemId: counts.head.id, reason: counts.headReason }
    : null;
  return {
    ...identity,
    depth: counts.depth,
    held: counts.held,
    capacity: counts.capacity,
    state: resolveQueueState(counts),
    head,
    oldestAgeSeconds: oldestAge(counts.counted),
    items: counts.items,
    itemsTruncated: counts.itemsTruncated ?? 0,
    ...meta,
    unavailableReason: null,
    partial,
  };
}

/** A loaded source with nothing in it: depth 0, held 0, no capacity to be full. */
export function emptyQueue(identity: QueueIdentity, meta: ReadMeta): DrawableQueue {
  return computedQueue(identity, meta, {
    depth: 0,
    held: 0,
    capacity: null,
    peak: 0,
    items: [],
    counted: [],
    head: null,
    headReason: "",
    retrying: false,
    full: false,
  });
}
