import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api } from "../../../api/client";
import type { TicketDetail } from "../../../api/client";
import type { LogLine } from "../../../api/runLogTypes";
import { selectMapAttempts } from "../../../lib/hive/agentMap";
import { ACTIVE_LEDGER_STATUSES } from "../../../lib/ledgerStatus";
import { RunLogModal } from "../../RunLogModal";
import { PaneSkeleton } from "../../ui/PaneSkeleton";
import "./HiveAgentMap.css";
import { useHiveClock } from "./HiveClock";
import { HiveRunsMap, type HiveRunInput } from "./HiveRunsMap";
import { POLL_MS } from "./hiveMapText";

const EMPTY_LINES: LogLine[] = [];

/**
 * Hive's map view: every agent run on this ticket, what it is doing now, and whether any of
 * its tool calls failed.
 *
 * It answers one question — "what is each agent run on this ticket doing right now, and did
 * any of its tool calls fail?" — and the two side lists are what answer it. The SVG beside
 * them says nothing absent from them.
 *
 * This is the data side: the ledger and each run's log, polled, and the run-log modal a row
 * opens. What one run is doing is decided by `HiveRunsMap`, which the scene gallery drives with
 * recorded logs through the same code.
 */
export function HiveAgentMap({ ticket }: { ticket: TicketDetail }) {
  const clock = useHiveClock();
  const [openRunId, setOpenRunId] = useState<string | null>(null);
  const ledger = useQuery({
    queryKey: ["ticket-ledger", ticket.id],
    queryFn: () => api.ticketLedger(ticket.id),
    refetchInterval: POLL_MS,
    meta: { errorTitle: "Load this ticket's agent runs" },
  });

  const attempts = useMemo(() => selectMapAttempts(ledger.data, clock.now()), [ledger.data, clock]);

  const logs = useQueries({
    queries: attempts.map((attempt) => ({
      // The same key the Logs tab and the run-log modal use, so one poll feeds all three.
      queryKey: ["run-log", attempt.runId],
      queryFn: () => api.runLog(attempt.runId),
      refetchInterval: ACTIVE_LEDGER_STATUSES.has(attempt.status.toLowerCase()) ? POLL_MS : false,
      meta: { errorTitle: `Load ${attempt.runCode}'s log` },
    })),
    // Structurally shared, so an unchanged poll hands back the same arrays.
    combine: (results) => ({
      lines: results.map((r) => r.data?.lines ?? EMPTY_LINES),
      failed: results.map((r) => r.isError),
      pending: results.map((r) => r.isPending),
      adapter: results.map((r) => r.data?.adapter ?? ""),
      expected: results.map((r) => r.data?.call_lines_expected ?? false),
      startedAt: results.map((r) => r.data?.started_at ?? null),
    }),
  });

  const runs = useMemo(
    () =>
      attempts.map(
        (attempt, i): HiveRunInput => ({
          ...attempt,
          adapter: logs.adapter[i] ?? "",
          callLinesExpected: logs.expected[i] ?? false,
          startedAt: logs.startedAt[i] ?? null,
          lines: logs.lines[i] ?? EMPTY_LINES,
          logPending: logs.pending[i] ?? false,
          logFailed: logs.failed[i] ?? false,
        }),
      ),
    [attempts, logs.adapter, logs.expected, logs.failed, logs.lines, logs.pending, logs.startedAt],
  );

  if (ledger.isPending) return <PaneSkeleton variant="block" label="Loading agent runs…" />;
  if (ledger.isError && !ledger.data) {
    return (
      <div className="hive-map__notice" role="alert">
        <div className="hive-map__notice-title">Couldn't load this ticket's agent runs</div>
        <div className="hive-map__notice-copy">Retrying every 2 seconds. The Logs tab shows the same runs.</div>
      </div>
    );
  }
  if (attempts.length === 0) {
    return (
      <div className="hive-map__notice">
        <div className="hive-map__notice-title">No agent has run on this ticket yet</div>
        <div className="hive-map__notice-copy">
          Advance the ticket to start its workflow; each run appears here with its tool calls.
        </div>
      </div>
    );
  }

  return (
    <>
      <HiveRunsMap runs={runs} onOpenRun={setOpenRunId} />
      <RunLogModal runId={openRunId} onClose={() => setOpenRunId(null)} />
    </>
  );
}
