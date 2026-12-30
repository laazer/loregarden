/**
 * What the lanes already ran.
 *
 * The board only shows live entries, so a ticket that blocked mid-pipeline used
 * to vanish the moment its lane released and was only recoverable with SQL.
 * These cards are that history — one per finished entry across every workspace
 * that shares the slot pool, badged with the outcome the orchestration reported
 * rather than the queue status it exited through.
 */
import { useCallback, useEffect, useState } from "react";

import {
  clearQueueHistory,
  listQueueHistory,
  type QueueHistoryEntry,
  type QueueHistoryOutcome,
} from "../lib/queueHistoryApi";
import { describeError, toastActionFailed } from "../state/toastStore";
import { Button } from "./ui/Button";
import { WhyDialog } from "./ui/WhyDialog";
import { peekTicket } from "../state/ticketPeekStore";
import { LoadFailed, NoMatches, NothingYet } from "./garden/GardenState";

const OUTCOME_FILTERS: { key: string; label: string }[] = [
  { key: "", label: "All" },
  { key: "blocked", label: "Blocked" },
  { key: "failed", label: "Failed" },
  { key: "succeeded", label: "Succeeded" },
];

const OUTCOME_LABEL: Record<QueueHistoryOutcome, string> = {
  succeeded: "Succeeded",
  blocked: "Blocked",
  failed: "Failed",
  cancelled: "Cancelled",
  running: "Running",
  unknown: "Unknown",
};

function formatDuration(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

function formatStamp(stamp: string | null): string {
  if (!stamp) return "";
  const parsed = new Date(stamp);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatWhen(entry: QueueHistoryEntry): string {
  return formatStamp(entry.finished_at ?? entry.started_at ?? entry.created_at);
}

export function QueueHistoryRail() {
  const [entries, setEntries] = useState<QueueHistoryEntry[]>([]);
  const [outcome, setOutcome] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [clearedAt, setClearedAt] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const page = await listQueueHistory({ outcome, limit: 25 });
      setEntries(page.entries);
      setClearedAt(page.cleared_at);
      setError("");
    } catch (err) {
      setError(describeError(err, "Failed to load queue history"));
    } finally {
      setLoading(false);
    }
  }, [outcome]);

  useEffect(() => {
    void load();
  }, [load]);

  const clear = useCallback(async () => {
    setClearing(true);
    try {
      await clearQueueHistory();
      await load();
    } catch (err) {
      toastActionFailed("Clear queue history", err);
    } finally {
      setClearing(false);
    }
  }, [load]);

  const emptyCopy = clearedAt
    ? `Nothing has finished since history was cleared ${formatStamp(clearedAt)}`
    : "Nothing has run through a lane yet";

  return (
    <>
      <div className="queue-history-heading">
        <div className="queue-rail-heading">Queue history</div>
        <Button
          variant="plain"
          compact
          disabled={clearing || entries.length === 0}
          title="Hide every finished run from this list. Runs stay on their tickets."
          onClick={() => void clear()}
        >
          {clearing ? "Clearing…" : "Clear"}
        </Button>
      </div>

      <div className="queue-history-filters tab-bar-scroll" role="tablist" aria-label="History outcomes">
        {OUTCOME_FILTERS.map((filter) => (
          <button
            key={filter.key || "all"}
            type="button"
            role="tab"
            aria-selected={outcome === filter.key}
            className={`tab-btn${outcome === filter.key ? " active" : ""}`}
            onClick={() => setOutcome(filter.key)}
          >
            {filter.label}
          </button>
        ))}
      </div>

      {error ? <LoadFailed line what="Run history" error={error} onRetry={load} /> : null}

      {!error && entries.length === 0 ? (
        loading ? (
          <p className="queue-rail-empty">Loading…</p>
        ) : outcome ? (
          <NoMatches
            line
            title={`No ${outcome} tickets in the history`}
            clearLabel="Show all"
            onClear={() => setOutcome("")}
          />
        ) : (
          <NothingYet line title={emptyCopy} action={null} />
        )
      ) : null}

      <div className="queue-history-list">
        {entries.map((entry) => (
          <div key={entry.entry_id} className="queue-history-item">
            <Button
              variant="plain"
              className="queue-history-card"
              onClick={() => peekTicket(entry.ticket_id)}
            >
              <span className="queue-history-title">{entry.ticket_title}</span>
              <span className={`queue-history-badge is-${entry.outcome}`}>
                {OUTCOME_LABEL[entry.outcome] ?? entry.outcome}
              </span>
              <span className="queue-history-meta">
                {entry.workspace_slug || entry.workspace_name} · {entry.ticket_external_id}
                {entry.slot_number > 0 ? ` · slot ${entry.slot_number}` : ""}
                {entry.last_stage_key ? ` · ${entry.last_stage_key}` : ""} ·{" "}
                {formatDuration(entry.duration_seconds)}
                {entry.retry_count ? ` · ${entry.retry_count} retries` : ""}
              </span>
              <span className="queue-history-when">{formatWhen(entry)}</span>
            </Button>
            {entry.failure_reason ? (
              <WhyDialog
                label={`Why ${entry.ticket_external_id || entry.ticket_title} ended`}
                title={OUTCOME_LABEL[entry.outcome] ?? entry.outcome}
                subtitle={entry.ticket_title}
              >
                <p className="why-recorded">{entry.failure_reason}</p>
              </WhyDialog>
            ) : null}
          </div>
        ))}
      </div>
    </>
  );
}
