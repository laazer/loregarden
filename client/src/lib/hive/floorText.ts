/**
 * What the Floor says about one run, in one place.
 *
 * `lg-hive-workplace-900`, R16 and R21. The row and its character carry the
 * same accessible name, so the template lives here rather than twice; and the
 * three readings that are never each other — the feed has no value, the value
 * is older than the window, the value is a real reading of nothing — are one
 * function returning a (text, className) pair the DOM can only render one of.
 */

import type { HiveLiveness, HiveRunBody, HiveRunStatus } from "./runBodies";

/** Said where the feed carried nothing, in a label and in a row's own text. */
const UNKNOWN_FIELD = "unknown";

export type FloorActivityKind = "unknown" | "stale" | "live";

export interface FloorActivity {
  kind: FloorActivityKind;
  /** What the operator reads. An em-dash for unknown — never a zero, never "idle". */
  text: string;
  /** What a screen reader reads, where the em-dash would say nothing. */
  ariaText: string;
  className: string;
}

/**
 * What a live run is doing, in the one word the row has room for.
 *
 * `wont_do` is "not done" rather than "cancelled" on purpose: the Floor takes
 * no write action, and a control named "cancel…" on a read-only surface reads
 * as one that cancels.
 */
const STATUS_WORD: Record<HiveRunStatus, string> = {
  running: "running",
  awaiting: "awaiting",
  blocked: "blocked",
  finished: "finished",
  pending: "idle",
  wont_do: "not done",
  unknown: UNKNOWN_FIELD,
};

/**
 * The run's activity, as one of three visually distinct readings.
 *
 * Unknown wins over stale, and both win over the status word: a status nobody
 * understands is an absence too, and an absence rendered as a real reading of
 * nothing is the collapse this exists to prevent.
 */
export function floorActivity(status: HiveRunStatus, liveness: HiveLiveness): FloorActivity {
  if (liveness === "unknown" || status === "unknown") {
    return {
      kind: "unknown",
      text: "—",
      ariaText: UNKNOWN_FIELD,
      className: "floor-activity floor-activity--unknown",
    };
  }
  if (liveness === "stale") {
    return {
      kind: "stale",
      text: "no current activity",
      ariaText: "no current activity",
      className: "floor-activity floor-activity--stale",
    };
  }
  return {
    kind: "live",
    text: STATUS_WORD[status],
    ariaText: STATUS_WORD[status],
    className: "floor-activity floor-activity--live",
  };
}

/** How long the run has been on its lane, for the label only (R12 keeps it there). */
export function formatFloorElapsed(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0s";
  const whole = Math.floor(seconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rest = whole % 60;
  if (hours > 0) return `${hours}h ${minutes}m`;
  if (minutes > 0) return `${minutes}m ${rest}s`;
  return `${rest}s`;
}

/** A field the feed carried, or the word that says it carried nothing. */
export function floorField(value: string | null): string {
  return value ?? UNKNOWN_FIELD;
}

const field = floorField;

/** The row's visible label: whose work it is, and which ticket. */
export function floorRowLabel(body: HiveRunBody): string {
  return `${field(body.workspaceName)} · ${field(body.ticketTitle)}`;
}

/**
 * The accessible name a row and its character share.
 *
 * The elapsed time and the staleness live here and nowhere else: R12 allows the
 * row exactly four visible fields, and a fifth would make it a table row.
 */
export function floorRunAriaLabel(body: HiveRunBody, activity: FloorActivity): string {
  return (
    `${field(body.agentId)} on ${field(body.stageKey)}, ` +
    `${field(body.ticketTitle)} in ${field(body.workspaceName)}, ` +
    `${activity.ariaText}, running ${formatFloorElapsed(body.elapsedSeconds)}`
  );
}

export { UNKNOWN_FIELD };
