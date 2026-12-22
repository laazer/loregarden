/**
 * Words for a nightly canary, shared by the Workspaces table's Canary column
 * and a workspace dashboard's Canary section, so both say the same thing.
 */

import type { CanaryNight, CanarySwitch, WorkspaceCanaries } from "../api/canaryApi";

export type CanaryTone = "ok" | "bad" | "warn" | "neutral";

export interface CanaryOutcome {
  /** "Passed", "Failed", "Timed out", "Running", "Missed", "Skipped", "Not tested". */
  word: string;
  /** Where it stopped, "" when it did not: "at implement", "at the readiness check". */
  where: string;
  tone: CanaryTone;
}

const POINT_WHERE: Record<string, string> = {
  readiness: "at the readiness check",
  setup: "at setup",
  dispatch: "at dispatch",
};

export function canaryOutcome(night: CanaryNight): CanaryOutcome {
  switch (night.status) {
    case "passed":
      return { word: "Passed", where: "", tone: "ok" };
    case "running":
      return { word: "Running", where: "", tone: "neutral" };
    case "missed":
      return { word: "Missed", where: "", tone: "warn" };
    case "skipped":
      // Not run: its inputs matched a recent pass, so it reads as that pass did.
      return { word: "Skipped", where: "", tone: "ok" };
    // Infrastructure stopped it (a provider limit, the network): the pipeline went untested.
    case "transient":
      return { word: "Not tested", where: night.failed_stage ? `at ${night.failed_stage}` : "", tone: "warn" };
    case "failed": {
      if (night.failed_at === "timeout") return { word: "Timed out", where: `at ${night.failed_stage}`, tone: "bad" };
      if (night.failed_at === "stage") return { word: "Failed", where: `at ${night.failed_stage}`, tone: "bad" };
      return { word: "Failed", where: POINT_WHERE[night.failed_at] ?? "", tone: "bad" };
    }
  }
}

/** Why the canary does not run, or null when it does. */
export function canaryOffReason(value: CanarySwitch): string | null {
  switch (value) {
    case "on":
      return null;
    case "off_everywhere":
      return "Off for every workspace (Settings → Canaries).";
    case "off_for_workspace":
      return "Off for this workspace (its profile sets canary.enabled: false).";
    case "sandbox":
      return "Not run on a sandbox server.";
  }
}

/** "07:00 UTC". */
export function canaryStartTime(utcHour: number): string {
  return `${String(utcHour).padStart(2, "0")}:00 UTC`;
}

/** Sort rank, worst first when descending: a failing canary is what needs the operator. */
export function canaryRank(history: WorkspaceCanaries | undefined): number {
  const latest = history?.nights[0];
  if (!latest) return 0;
  return { failed: 5, transient: 4, missed: 3, running: 2, passed: 1, skipped: 1 }[latest.status];
}

/** "12-09": the night without its year, as a column of recent nights reads it. */
export function shortNight(night: string): string {
  return night.slice(5);
}

/** "11.6M tokens", or "unmeasured" when no run reported a figure. */
export function canaryTokens(night: CanaryNight): string {
  if (night.total_tokens === null) return "unmeasured";
  const n = night.total_tokens;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${Math.round(n / 1_000)}k`;
  return n.toLocaleString();
}

/** "29 min", "2 h 10 min", or "—" when it never finished. */
export function canaryWallTime(night: CanaryNight): string {
  if (night.wall_seconds === null) return "—";
  const minutes = Math.round(night.wall_seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}
