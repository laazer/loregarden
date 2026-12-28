import type { TicketStatusSummary } from "../../api/types";
import { waitingDetail, waitingTotal, type WaitingOnYou } from "../../lib/workspaceStanding";

interface CellProps<T> {
  value: T | undefined;
  failed: boolean;
}

const unloaded = (failed: boolean) => (
  <span className="studio-index-muted">{failed ? "Not loaded" : "…"}</span>
);

/** The number that decides which workspace to open, and what it is made of. */
export function WaitingCell({ value, failed }: CellProps<WaitingOnYou | "none">) {
  if (value === undefined) return unloaded(failed);
  if (value === "none") return <span className="studio-index-muted">Nothing</span>;
  return (
    <span className="workspaces-waiting">
      <strong>{waitingTotal(value)}</strong> <span className="workspaces-cell-note">{waitingDetail(value)}</span>
    </span>
  );
}

/** Started tickets, and how many of them something is working on right now. */
export function MovingCell({ value, failed }: CellProps<TicketStatusSummary>) {
  if (value === undefined) return unloaded(failed);
  const moving = [
    value.running ? `${value.running} running` : "",
    value.awaiting ? `${value.awaiting} awaiting an answer` : "",
    value.queued ? `${value.queued} queued` : "",
  ].filter(Boolean);
  return (
    <>
      {value.in_progress.toLocaleString()}{" "}
      <span className="workspaces-cell-note">{moving.length > 0 ? moving.join(", ") : value.in_progress ? "all idle" : ""}</span>
    </>
  );
}
