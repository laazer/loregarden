import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";

import type { ApprovalHistoryItem, ApprovalRelay } from "../../api/chatTypes";
import { api } from "../../api/client";
import { formatLocalTimestamp, formatRelativeAge } from "../../lib/timestamps";
import { navigateToTicketTab } from "../../lib/useAppNavigation";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { StatusChip } from "../ui/StatusChip";

/** Rows shown before "Show all": enough for a typical ticket (most have under 10). */
const VISIBLE_ROWS = 8;

/** `stale_stage_cards.SUPERSEDED_BY` — the `resolved_by` a requeue writes. */
const SUPERSEDED_BY = "superseded";

/** The same question answered the same way, on the same ticket — one row with a count. */
interface DecisionGroup {
  latest: ApprovalHistoryItem;
  count: number;
}

/**
 * Agents ask the same permission over and over ("Allow Bash" twenty times on one
 * ticket). Listed raw, the one gate decision that mattered drowns in them.
 * Newest-first order is kept, by each group's latest answer.
 */
function groupDecisions(items: ApprovalHistoryItem[]): DecisionGroup[] {
  const groups = new Map<string, DecisionGroup>();
  for (const item of items) {
    const key = `${item.ticket_id}\u0000${item.title}\u0000${item.status}\u0000${item.resolved_by}`;
    const group = groups.get(key);
    if (group) group.count += 1;
    else groups.set(key, { latest: item, count: 1 });
  }
  return [...groups.values()];
}

/** Who answered for the operator, and the words they answered with: the answer is only theirs because of these. */
function RelayNote({ relay }: { relay: ApprovalRelay }) {
  const where = relay.source === "outside_loregarden" ? ", said outside Loregarden" : "";
  const text = `${relay.relayed_by} relayed “${relay.operator_words}”${where}`;
  return (
    <span className="approval-history-meta approval-history-relay" title={text}>
      {text}
    </span>
  );
}

/**
 * The requeue took this decision itself, rather than nobody answering it:
 * `stale_stage_cards.SUPERSEDED_BY` closes the block's card when the stage it
 * blocked is requeued.
 */
function isSuperseded(item: ApprovalHistoryItem): boolean {
  return item.status === "ignored" && item.resolved_by === SUPERSEDED_BY;
}

function outcomeLabel(item: ApprovalHistoryItem): string {
  if (item.status === "rejected") return "Rejected";
  if (item.status === "ignored") {
    if (isSuperseded(item)) return "Superseded";
    return "Ignored";
  }
  return item.resolved_by === "automation" ? "Auto-approved" : "Approved";
}

/** The grounds the requeue closed the card on — visible, so the row's accessible name carries it. */
function ClosedReason({ reason }: { reason: string }) {
  return (
    <span className="approval-history-meta approval-history-reason" title={reason}>
      {reason}
    </span>
  );
}

/**
 * What has already been decided on this ticket: the operator's way to answer
 * "did I sign this off, and when?" without digging through the Timeline.
 */
export function ApprovalHistoryList({ ticketId }: { ticketId: string }) {
  const [showAll, setShowAll] = useState(false);
  /** The last failure's words, which the query drops the moment a retry starts. */
  const lastFailure = useRef("");
  const history = useQuery({
    queryKey: ["approval-history", ticketId],
    queryFn: () => api.approvalHistory(ticketId),
  });

  // A refetch after a failure resets the query to pending with its error cleared
  // (TanStack's `fetchState` does that whenever there is no data), so `isError`
  // goes false mid-retry. The pane has to remember its own failure, or "Try again"
  // blinks it back to the loading note — which reads as a fresh load of a ticket
  // that has no decisions.
  if (history.error) lastFailure.current = describeError(history.error, "the request failed");
  const failed = history.errorUpdatedAt > history.dataUpdatedAt && history.data === undefined;

  if (failed) {
    return (
      <div className="approvals-view-error" role="alert">
        Could not load past decisions: {lastFailure.current}.{" "}
        <Button
          variant="plain"
          className="approval-inline-toggle"
          disabled={history.isFetching}
          onClick={() => void history.refetch()}
        >
          Try again
        </Button>
      </div>
    );
  }
  if (history.isLoading) {
    return <div className="approvals-view-note">Loading past decisions…</div>;
  }

  const groups = groupDecisions(history.data ?? []);
  if (!groups.length) {
    return <div className="approvals-view-note">No approvals have been decided on this ticket yet.</div>;
  }
  const visible = showAll ? groups : groups.slice(0, VISIBLE_ROWS);

  return (
    <>
      <ul className="approval-history">
        {visible.map(({ latest, count }) => (
          <li key={latest.id}>
            <Button
              variant="plain"
              className="approval-history-row"
              title={`Open ${latest.ticket_external_id || "this ticket"}'s Timeline`}
              onClick={() => navigateToTicketTab(latest.ticket_id, "timeline")}
            >
              {/* overflow-ok: one of five fixed outcome labels; its min-width is sized to the longest */}
              <span
                className={`approval-history-outcome approval-history-outcome--${
                  isSuperseded(latest) ? SUPERSEDED_BY : latest.status
                }`}
              >
                {outcomeLabel(latest)}
              </span>
              <span className="approval-history-title" title={latest.title}>
                {latest.title}
              </span>
              {isSuperseded(latest) && latest.closed_reason ? (
                <ClosedReason reason={latest.closed_reason} />
              ) : null}
              {latest.merged_later ? <StatusChip tone="done" label="Merged later" /> : null}
              {latest.relay ? <RelayNote relay={latest.relay} /> : null}
              {count > 1 ? <span className="approval-history-meta">×{count}</span> : null}
              {latest.ticket_id !== ticketId && latest.ticket_external_id ? (
                <span className="approval-history-meta approval-history-scope" title={latest.ticket_external_id}>
                  {latest.ticket_external_id}
                </span>
              ) : null}
              {latest.stage_name ? (
                <span className="approval-history-meta approval-history-stage" title={latest.stage_name}>
                  {latest.stage_name}
                </span>
              ) : null}
              <span className="approval-history-when" title={formatLocalTimestamp(latest.resolved_at)}>
                {formatRelativeAge(latest.resolved_at) || "—"}
              </span>
            </Button>
          </li>
        ))}
      </ul>
      {groups.length > VISIBLE_ROWS ? (
        <Button
          variant="plain"
          className="approval-inline-toggle"
          aria-expanded={showAll}
          onClick={() => setShowAll(!showAll)}
        >
          {showAll ? "Show fewer" : `Show all ${groups.length}`}
        </Button>
      ) : null}
    </>
  );
}
