/**
 * The tickets holding execution slots right now, one entry each.
 *
 * Read from the queue's `activeRuns`, which `QueueStatusProvider` subscribes to
 * once for the whole app. A lane holds its slot across every stage, so the same
 * ticket can appear behind more than one run row; the longest-running row is
 * the one that describes the slot.
 */

import { duration } from "./duration";
import type { ActiveRun } from "./queueSocket";

/** Statuses where an agent is still on the work, matching the queue's cards. */
export const LIVE_RUN_STATUSES = new Set(["running", "awaiting_permission"]);

export function runningTickets(activeRuns: ActiveRun[]): ActiveRun[] {
  const byTicket = new Map<string, ActiveRun>();
  for (const run of activeRuns) {
    if (!run.ticket_id) continue;
    const seen = byTicket.get(run.ticket_id);
    if (!seen || run.elapsed_seconds > seen.elapsed_seconds) byTicket.set(run.ticket_id, run);
  }
  return [...byTicket.values()].sort((a, b) => a.slot_number - b.slot_number);
}

/**
 * Quiet long enough to be worth a look. Over 14 days of live runs, 73 of 920
 * went more than ten minutes without a log line at some point. Long image
 * generations and test suites write nothing while they run, so a shorter
 * threshold would flag healthy work.
 */
export const QUIET_FLAG_SECONDS = 600;

/** Below this, the run is just between lines and saying so is noise. */
const QUIET_SHOWN_SECONDS = 60;

export interface RunQuiet {
  label: string;
  flagged: boolean;
}

/** How long a live run has written nothing, or null when it is writing. */
export function runQuiet(run: ActiveRun): RunQuiet | null {
  const quiet = run.activity_quiet_seconds;
  if (quiet == null || quiet < QUIET_SHOWN_SECONDS) return null;
  return { label: `quiet ${duration(quiet)}`, flagged: quiet >= QUIET_FLAG_SECONDS };
}
