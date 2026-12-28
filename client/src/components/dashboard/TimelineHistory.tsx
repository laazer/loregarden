import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";

import { api } from "../../api/client";
import { formatShortTime } from "../../lib/ticketOutputs";
import { formatLocalTimestamp } from "../../lib/timestamps";
import { historyLines, type HistoryLine } from "../../utils/ticketHistory";
import { Button } from "../ui/Button";

/** Past this a line is a paragraph, and opens on request instead of filling the list. */
const LONG_LINE_CHARS = 160;

/** Lines shown in a between-visits row before "N more". */
const BETWEEN_PREVIEW = 3;

/**
 * A ticket's transition history (state moves, gates, the orchestrator's
 * decisions) as lines, oldest first, for the timeline to weave in among its
 * stage visits (`lib/ticketTimelineHistory.ts`). Same key as every other reader
 * of the history, so they share one fetch.
 *
 * Gate evaluations are here too (lg-workflow-integrity-684): recorded all along
 * and filtered out of every reader, they are the one thing worth watching on an
 * unattended run.
 */
export function useTicketHistoryLines(ticketId: string, isActive: boolean) {
  const history = useQuery({
    queryKey: ["ticket-history", ticketId],
    queryFn: () => api.ticketHistory(ticketId),
    enabled: Boolean(ticketId),
    refetchInterval: isActive ? 2000 : false,
  });
  const lines = useMemo(() => (history.data ? historyLines(history.data) : []), [history.data]);
  return { history, lines };
}

/** What the control plane decided while a stage visit ran, inside that visit's body. */
export function VisitHistory({ lines }: { lines: readonly HistoryLine[] }) {
  if (lines.length === 0) return null;
  return (
    <ol className="tl-history-list tl-visit-history" aria-label="Decisions on this stage">
      {lines.map((line) => (
        <HistoryRow key={line.id} line={line} />
      ))}
    </ol>
  );
}

/**
 * Lines about the ticket rather than one stage (state moves, a hold, a requeue
 * for the next pass) at the point in the timeline where they happened. Newest
 * first, like the visits around them; past three, the rest open on request.
 */
export function BetweenVisits({ lines }: { lines: readonly HistoryLine[] }) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const shown = open ? lines : lines.slice(0, BETWEEN_PREVIEW);
  const hidden = lines.length - shown.length;
  return (
    <li className="tl-between">
      <span className="tl-between-dot" aria-hidden />
      <ol id={listId} className="tl-history-list">
        {shown.map((line) => (
          <HistoryRow key={line.id} line={line} />
        ))}
      </ol>
      {hidden > 0 ? (
        <Button variant="plain" className="tl-link tl-between-more" aria-controls={listId} onClick={() => setOpen(true)}>
          {hidden} more
        </Button>
      ) : null}
    </li>
  );
}

function HistoryRow({ line }: { line: HistoryLine }) {
  const long = line.text.length > LONG_LINE_CHARS;
  return (
    <li className={`tl-history-row tl-history-row--${line.tone}`}>
      <time className="tl-history-when" dateTime={line.at} title={formatLocalTimestamp(line.at)}>
        {formatShortTime(line.at)}
      </time>
      {long || line.detail ? (
        // A native <details>: reachable by Tab, toggled by Enter/Space, and
        // announced as expandable without any state of our own.
        <details className="tl-history-detail">
          {/* Clamped to one line until opened; opening unclamps it (CSS). */}
          <summary className="tl-history-text">{line.text}</summary>
          {line.detail ? <p className="tl-history-full">{line.detail}</p> : null}
        </details>
      ) : (
        <span className="tl-history-text">{line.text}</span>
      )}
    </li>
  );
}
