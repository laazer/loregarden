import { request } from "./http";

/** Mirrors `SourceState` in `services/workspace_metrics.py`. */
export type MetricsSourceState = "ok" | "missing" | "unreadable";

/** Mirrors `DailyTiming`. */
export interface DailyTiming {
  /** A UTC day, `YYYY-MM-DD`. */
  day: string;
  runs: number;
  median_seconds: number | null;
  failed: number;
  median_tests: number | null;
}

/** Mirrors `TimingSeries`. */
export interface TimingSeries {
  source: MetricsSourceState;
  /** Why the series is missing or unreadable, or what was skipped reading it; "" when nothing. */
  detail: string;
  days: DailyTiming[];
  runs: number;
  failed: number;
  recent_median_seconds: number | null;
  previous_median_seconds: number | null;
}

/** Mirrors `FileTiming`. */
export interface FileTiming {
  file: string;
  runs: number;
  recent_median_seconds: number | null;
  previous_median_seconds: number | null;
  max_seconds: number;
}

/** Mirrors `WorkspaceMetrics`. */
export interface WorkspaceMetrics {
  workspace_slug: string;
  window_days: number;
  compare_days: number;
  generated_at: string;
  merge_queue: TimingSeries;
  pre_push: TimingSeries;
  push_budget_seconds: number | null;
  push_log_keep_days: number;
  file_timed_runs: number;
  slowest_files: FileTiming[];
}

/** Mirrors `WINDOWS`: the windows the endpoint answers. */
export const METRICS_WINDOWS = [14, 30, 90] as const;
export type MetricsWindow = (typeof METRICS_WINDOWS)[number];

export const workspaceMetricsKeys = {
  metrics: (slug: string, days: MetricsWindow) => ["workspace-metrics", slug, days] as const,
};

export const workspaceMetricsApi = {
  metrics: (slug: string, days: MetricsWindow) =>
    request<WorkspaceMetrics>(`/api/workspaces/${encodeURIComponent(slug)}/metrics?days=${days}`),
};
