/**
 * One body per live run: the whole seam between the queue feed and the Floor.
 *
 * `lg-hive-workplace-900`. The world model used to take one ticket's
 * `WorkflowStageView[]` and fold it to one entry per agent. The Floor is
 * machine-wide and asks a different question — who is working right now — so
 * its input is the labelled `active_runs` feed, one body per run, and crews are
 * not expanded: one run is one agent.
 *
 * It is pure and takes `now` as a parameter, and it **never sorts, filters or
 * groups**. The feed promises the order (`get_active_runs` sorts by
 * `assigned_at` then `run_id`), and a second opinion here would reshuffle the
 * office on every poll.
 *
 * Nothing is coalesced. "The feed has no value" and "the feed read nothing" are
 * different facts about a run, and the three renderings that keep them apart
 * (`lib/hive/floorText.ts`) can only do so if the absence survives this far.
 */

import type { ActiveRun } from "../queueSocket";

/** What the Floor draws a body as. `unknown` is a third thing, never a zero. */
export type HiveRunStatus =
  | "running"
  | "awaiting"
  | "blocked"
  | "finished"
  | "pending"
  | "wont_do"
  | "unknown";

/** How recently the run claimed its lease — or that it never said. */
export type HiveLiveness = "live" | "stale" | "unknown";

export interface HiveRunBody {
  /** The run id. The body's identity on the floor, and its desk's key. */
  id: string;
  /** The ticket this run is working. `""` when the feed carries none. */
  ticketId: string;
  ticketTitle: string | null;
  workspaceName: string | null;
  workspaceSlug: string | null;
  /** `agent_name`, falling back to `agent_id`; null when the feed has neither. */
  agentId: string | null;
  stageKey: string | null;
  status: HiveRunStatus;
  elapsedSeconds: number;
  /** ISO instant of the run's last lease renewal, or null when it never said. */
  lastSeenAt: string | null;
  liveness: HiveLiveness;
}

/**
 * How old a lease renewal may be before the run counts as quiet rather than
 * live, derived from the server's own two numbers rather than picked. A bare
 * 300000 here is the defect this comment exists to prevent.
 *
 * `run_lease.py:61` RENEWAL_INTERVAL_SECONDS is 120 — clalt's two minutes would
 * false-positive on a run that has just renewed — and `run_lease.py:55`
 * AGENT_RUN_LEASE is ten minutes, past which the run is dead rather than quiet.
 */
export const FLOOR_STALE_AFTER_MS = 300_000;

/**
 * The card statuses the server sends, mapped onto what the floor can draw.
 *
 * Anything absent is `unknown` on purpose. A `default: "running"` would read a
 * status nobody understands as twelve busy agents, which is the one lie the
 * whole unknown/stale/idle design exists to prevent.
 */
const STATUS_MAP: Record<string, HiveRunStatus> = {
  running: "running",
  awaiting_permission: "awaiting",
  blocked: "blocked",
  repairing: "blocked",
  failed: "blocked",
  succeeded: "finished",
  queued: "pending",
  cancelled: "wont_do",
};

/** A string the feed sent, or null when what it sent was nothing at all. */
function present(value: string | null | undefined): string | null {
  if (value === null || value === undefined) return null;
  return value === "" ? null : value;
}

/**
 * A trailing `Z` or a `+hh:mm` / `-hh:mm` offset on an ISO date-time.
 *
 * Anchored to the end so the `-` in a date (`2026-11-27`) and the `:` in a
 * time cannot be mistaken for one.
 */
const ISO_OFFSET = /(?:Z|[+-]\d{2}:?\d{2})$/;

/**
 * The feed's stamp as an unambiguous instant.
 *
 * The server normalises its stamps to aware UTC, but the column they come from
 * reads back naive from SQLite, so an offsetless `"2026-11-27T09:56:17.469742"`
 * is a form this has to keep accepting — from an older server, and from any
 * other reader of that column. ECMA-262 parses a date-time with no offset as
 * the browser's *local* time, which would shift every age by the operator's own
 * offset: west of UTC a run quiet for four hours reads live, east of it a run
 * that renewed seconds ago reads stale. Naive means UTC here, as it does
 * server-side. `lib/referenceLibrary.ts` does the same for the same wire form.
 */
function parseInstant(iso: string): number {
  return Date.parse(ISO_OFFSET.test(iso) ? iso : `${iso}Z`);
}

/** Live, stale, or never said — decided against the `now` the caller passes. */
export function livenessAt(lastSeenAt: string | null, now: number): HiveLiveness {
  if (lastSeenAt === null) return "unknown";
  const seen = parseInstant(lastSeenAt);
  if (Number.isNaN(seen)) return "unknown";
  // A stamp in the future is clock skew between the server and the browser,
  // which is ordinary; a negative age must not read as older than the window.
  return now - seen > FLOOR_STALE_AFTER_MS ? "stale" : "live";
}

/** One body per run, in the feed's own order. */
export function hiveBodiesFromRuns(runs: readonly ActiveRun[], now: number): HiveRunBody[] {
  return runs.map((run): HiveRunBody => {
    const lastSeenAt = present(run.last_seen_at);
    return {
      id: run.run_id,
      ticketId: run.ticket_id,
      ticketTitle: present(run.ticket_title),
      workspaceName: present(run.workspace_name),
      workspaceSlug: present(run.workspace_slug),
      agentId: present(run.agent_name) ?? present(run.agent_id),
      stageKey: present(run.stage_key),
      status: STATUS_MAP[run.status] ?? "unknown",
      elapsedSeconds: run.elapsed_seconds,
      lastSeenAt,
      liveness: livenessAt(lastSeenAt, now),
    };
  });
}
