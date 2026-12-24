/**
 * Drive: an initiative's triage thread waking itself when the initiative
 * stalls (`server/loregarden/services/initiative_drive.py`).
 */

export type DriveTrigger =
  | "autopilot_paused"
  | "member_blocked"
  | "landing_stalled"
  | "ci_failing"
  | "autopilot_idle"
  | "thread_unpushed"
  | "turn_failed"
  | "thread_unlanded"
  | "wait_abandoned";

export type DriveWakeOutcome =
  | "running"
  | "progress"
  | "no_progress"
  | "failed"
  | "stopped_finished"
  | "stopped_no_progress"
  | "stopped_no_thread";

export interface DriveCondition {
  key: string;
  trigger: DriveTrigger;
  /** One line naming the stall, for the operator and the agent alike. */
  label: string;
}

/** The done ledger reduced to the numbers progress is judged on. */
export interface DriveLedgerCounts {
  /** On main, plus won't-do. */
  settled: number;
  total: number;
  /** Done but not on main. */
  off_main: number;
  /** Blocked, or waiting on a person. */
  stuck: number;
  ready: number;
  finished: boolean;
}

/** One time Drive woke the thread, or turned itself off. */
export interface DriveWake {
  id: string;
  /** Null on a row where Drive turned itself off. */
  trigger: DriveTrigger | null;
  conditions: DriveCondition[];
  outcome: DriveWakeOutcome;
  /** Write tool calls the woken turn made, in order. */
  moves: string[];
  ledger_before: DriveLedgerCounts | null;
  ledger_after: DriveLedgerCounts | null;
  note: string;
  created_at: string;
  settled_at: string | null;
}

export interface DriveView {
  enabled: boolean;
  /** Why Drive turned itself off; blank when it has not. */
  stopped_reason: string;
  has_thread: boolean;
  /** False on a sandbox server, where the loop that wakes it never runs. */
  available: boolean;
  last_wake: DriveWake | null;
}

/** The order a wake names its triggers in (`DriveTrigger` on the server). */
export const DRIVE_TRIGGER_ORDER: readonly DriveTrigger[] = [
  "autopilot_paused",
  "member_blocked",
  "landing_stalled",
  "ci_failing",
  "autopilot_idle",
  "thread_unpushed",
  "turn_failed",
  "thread_unlanded",
  "wait_abandoned",
];

export const DRIVE_TRIGGER_LABEL: Record<DriveTrigger, string> = {
  autopilot_paused: "Autopilot breaker tripped",
  member_blocked: "An item went blocked",
  landing_stalled: "A landing sat off main",
  ci_failing: "A landing PR failed CI",
  autopilot_idle: "Autopilot idle with ready work",
  thread_unpushed: "This thread's work was never pushed",
  turn_failed: "This thread's last turn failed",
  thread_unlanded: "This thread's pushed work isn't landing",
  wait_abandoned: "Background work ended with no turn",
};

export const DRIVE_OUTCOME_LABEL: Record<DriveWakeOutcome, string> = {
  running: "Working",
  progress: "Moved the ledger",
  no_progress: "Nothing moved",
  failed: "Failed",
  stopped_finished: "Stopped: finished",
  stopped_no_progress: "Stopped: no progress",
  stopped_no_thread: "Stopped: no thread",
};
