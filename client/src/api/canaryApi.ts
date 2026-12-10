/**
 * Nightly canary history (`api/canaries.py`): each workspace's recent nights.
 *
 * Own module, like `mergeQueueApi`: `client.ts` does not need to grow for it.
 */

import { request } from "./http";

/** Mirrors `CanaryStatus`. */
export type CanaryStatus = "running" | "passed" | "failed" | "missed";

/** Mirrors `CanaryFailurePoint`; "" when it did not fail. */
export type CanaryFailurePoint = "" | "readiness" | "setup" | "dispatch" | "stage" | "timeout";

/** Mirrors `CanarySwitch`. */
export type CanarySwitch = "on" | "off_everywhere" | "off_for_workspace" | "sandbox";

/** Mirrors `services/canary_history.CanaryNight`. */
export interface CanaryNight {
  /** The UTC date the night is named for, `YYYY-MM-DD`. */
  night: string;
  status: CanaryStatus;
  failed_at: CanaryFailurePoint;
  /** The workflow stage, when `failed_at` is `stage` or `timeout`. */
  failed_stage: string;
  cause: string;
  /** The canary's ticket while it exists; null once a pass purged it. */
  ticket_id: string | null;
  ticket_external_id: string;
  runs: number;
  /** Null when no run reported a figure: unmeasured, not free. */
  total_tokens: number | null;
  wall_seconds: number | null;
  started_at: string;
  finished_at: string | null;
}

/** Mirrors `services/canary_history.WorkspaceCanaries`. */
export interface WorkspaceCanaries {
  workspace_slug: string;
  switch: CanarySwitch;
  /** The UTC hour each night's canary starts. */
  utc_hour: number;
  /** Newest night first. */
  nights: CanaryNight[];
}

export const canaryKeys = {
  all: ["canaries"] as const,
  workspace: (slug: string) => ["canaries", slug] as const,
};

export const canaryApi = {
  /** Every workspace's last `nights` canaries (the server's default is 7). */
  list: () => request<WorkspaceCanaries[]>("/api/canaries"),
  workspace: (slug: string) => request<WorkspaceCanaries>(`/api/canaries/${encodeURIComponent(slug)}`),
};
