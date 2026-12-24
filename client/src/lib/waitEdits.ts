/**
 * The ticket PATCH that changes a parked ticket's wait from the Waiting page.
 *
 * A wait is replaced whole (`ticket_manual_edit` settles the old one and starts
 * the new), so every edit resends what it keeps: the reason, the kind, the date
 * and the ticket it waits for.
 */

import type { WaitDetail } from "../api/waitingApi";

export interface WaitPatch {
  wait_reason: string;
  wait_kind: WaitDetail["kind"];
  wake_at?: string;
  waits_for?: string;
}

/**
 * Give the wait a new day to wake on. Any wait with a day becomes a date wait:
 * the wake sweep wakes only those on their day, so a person or ticket wait
 * given a date would otherwise sit on the calendar and never wake.
 */
export function moveDatePatch(wait: WaitDetail, day: string): WaitPatch {
  return { wait_reason: wait.reason, wait_kind: "date", wake_at: day };
}

/**
 * Why the reason cannot be edited as it stands, or null when it can. A date
 * wait whose day has passed cannot be restated with that day (the server
 * refuses a wake date already gone), so it is moved or woken instead.
 */
export function reasonEditRefusal(wait: WaitDetail): string | null {
  return wait.kind === "date" && wait.overdue
    ? "Its date has passed: move the date or wake it first"
    : null;
}

export function editReasonPatch(wait: WaitDetail, reason: string): WaitPatch {
  const patch: WaitPatch = { wait_reason: reason.trim(), wait_kind: wait.kind };
  const day = wait.wake_on ?? wait.wake_at;
  if (day && !wait.overdue) patch.wake_at = day;
  if (wait.waits_for) patch.waits_for = wait.waits_for.id;
  return patch;
}

/** Tomorrow in the operator's zone: the earliest day the server takes. */
export function tomorrowIso(now: Date = new Date()): string {
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const month = String(day.getMonth() + 1).padStart(2, "0");
  const date = String(day.getDate()).padStart(2, "0");
  return `${day.getFullYear()}-${month}-${date}`;
}
