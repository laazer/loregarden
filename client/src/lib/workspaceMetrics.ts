import type { FileTiming } from "../api/workspaceMetricsApi";

/**
 * How much a median moved between the previous window and the recent one, as
 * "+16%" / "−8%" / "no change"; null when either side has no runs to compare.
 */
export function medianChange(recent: number | null, previous: number | null): string | null {
  if (recent === null || previous === null || previous <= 0) return null;
  const percent = Math.round(((recent - previous) / previous) * 100);
  if (percent === 0) return "no change";
  return percent > 0 ? `+${percent}%` : `−${Math.abs(percent)}%`;
}

/** Slower is the direction this page exists to catch. */
export function changeTone(recent: number | null, previous: number | null): "slower" | "faster" | "flat" {
  const change = medianChange(recent, previous);
  if (change === null || change === "no change") return "flat";
  return change.startsWith("+") ? "slower" : "faster";
}

export const FILE_SORT_KEYS = ["file", "runs", "recent", "previous", "change", "max"] as const;
export type FileSortKey = (typeof FILE_SORT_KEYS)[number];

function fileChangeSeconds(row: FileTiming): number | null {
  if (row.recent_median_seconds === null || row.previous_median_seconds === null) return null;
  return row.recent_median_seconds - row.previous_median_seconds;
}

function sortValue(row: FileTiming, key: FileSortKey): number | string | null {
  switch (key) {
    case "file":
      return row.file;
    case "runs":
      return row.runs;
    case "recent":
      return row.recent_median_seconds;
    case "previous":
      return row.previous_median_seconds;
    case "change":
      return fileChangeSeconds(row);
    case "max":
      return row.max_seconds;
  }
}

function slowestFirst(a: FileTiming, b: FileTiming): number {
  return (
    (b.recent_median_seconds ?? b.max_seconds) - (a.recent_median_seconds ?? a.max_seconds) ||
    a.file.localeCompare(b.file)
  );
}

/**
 * The slowest-files rows in the order a column asks for. A row with nothing to
 * compare (no runs in a window) sorts last either way, so "grew most" never
 * opens on files that were simply not run; among themselves, those go slowest
 * first, since a new log has nothing earlier to compare for any file.
 */
export function sortFileTimings(rows: readonly FileTiming[], key: FileSortKey, descending: boolean): FileTiming[] {
  return [...rows].sort((a, b) => {
    const left = sortValue(a, key);
    const right = sortValue(b, key);
    if (left === null || right === null) {
      if (left === right) return slowestFirst(a, b);
      return left === null ? 1 : -1;
    }
    const order = typeof left === "string" ? left.localeCompare(String(right)) : left - (right as number);
    if (order === 0) return a.file.localeCompare(b.file);
    return descending ? -order : order;
  });
}

/** Signed seconds a file's median moved, "+12.0s" / "−3.5s"; "—" when it cannot be compared. */
export function fileChange(row: FileTiming): string {
  const seconds = fileChangeSeconds(row);
  if (seconds === null) return "—";
  const magnitude = `${Math.abs(seconds).toFixed(1)}s`;
  if (seconds === 0) return "0.0s";
  return seconds > 0 ? `+${magnitude}` : `−${magnitude}`;
}
