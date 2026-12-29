import type { MergeQueueEntry } from "../../api/mergeQueueApi";
import { formatRelativeAge } from "../../lib/timestamps";
import { Button } from "../ui/Button";
import { EntryChecks } from "./EntryChecks";
import { WhyStopped } from "./WhyStopped";
import { entryHeadline, entryName, isStopped } from "./mergeQueueLabels";
import type { QueueAction } from "./useMergeQueueActions";
import "./MergeQueue.css";

export type ActOnEntry = (entry: MergeQueueEntry, action: QueueAction) => void;

/** An entry's name: opens its ticket where the surface can, else its pull request. */
export function EntryName({
  entry,
  onOpenTicket,
}: {
  entry: MergeQueueEntry;
  onOpenTicket?: (ticketId: string) => void;
}) {
  const ticketId = entry.ticket_id;
  const name = entryName(entry);
  return onOpenTicket && ticketId !== null ? (
    <Button variant="plain" className="mq-name" title={name} onClick={() => onOpenTicket(ticketId)}>
      {name}
    </Button>
  ) : (
    <a className="mq-name" title={name} href={entry.pr_url} target="_blank" rel="noreferrer">
      {name}
    </a>
  );
}

/**
 * The one entry being read, under the tree: what it is, how it stands, what to
 * do. Every line is a single line, so picking another entry moves nothing.
 */
export function MergeQueueCard({
  entry,
  now,
  busy,
  onAct,
  onOpenTicket,
  liveChecks,
}: {
  entry: MergeQueueEntry;
  now: Date;
  busy: QueueAction | undefined;
  onAct: ActOnEntry;
  /** Without it (or for a PR with no ticket) the name opens the pull request. */
  onOpenTicket?: (ticketId: string) => void;
  /**
   * Read the checks from GitHub every poll (true), or show what the loop
   * recorded on its last cycle (false). Surfaces that are open all the time and
   * span every workspace (Home, Lanes) use the record, so they never ask GitHub.
   */
  liveChecks: boolean;
}) {
  const stopped = isStopped(entry.state);
  return (
    <div className="mq-card" role="group" aria-label={`Pull request #${entry.pr_number}`}>
      <div className="mq-card-copy">
        <EntryName entry={entry} onOpenTicket={onOpenTicket} />
        <p className="mq-standing">
          <span className="mq-headline" data-state={entry.state}>
            {entryHeadline(entry)}
          </span>{" "}
          <span>{formatRelativeAge(entry.state_changed_at, now) || "just now"}</span>{" "}
          <a className="mq-id" href={entry.pr_url} target="_blank" rel="noreferrer">
            #{entry.pr_number}
          </a>
        </p>
      </div>
      <div className="mq-card-actions">
        {stopped ? <WhyStopped entry={entry} /> : null}
        <MergeQueueEntryActions entry={entry} busy={busy} onAct={onAct} />
      </div>
      {(entry.is_head && entry.state === "testing") || entry.state === "failed" ? (
        <div className="mq-card-checks">
          <EntryChecks key={entry.id} entry={entry} live={liveChecks && !stopped} />
        </div>
      ) : null}
    </div>
  );
}

/** Withdraw while it is still safe (the head, or anything queued); retry once it stopped. */
export function MergeQueueEntryActions({
  entry,
  busy,
  onAct,
}: {
  entry: MergeQueueEntry;
  busy: QueueAction | undefined;
  onAct: ActOnEntry;
}) {
  return (
    <>
      {entry.can_withdraw && entry.is_head ? (
        <Button
          variant="secondary"
          compact
          disabled={busy !== undefined}
          aria-busy={busy === "withdraw"}
          onClick={() => onAct(entry, "withdraw")}
          aria-label={`Withdraw PR #${entry.pr_number} from the merge queue`}
        >
          {busy === "withdraw" ? "Withdrawing…" : "Withdraw"}
        </Button>
      ) : null}
      {entry.can_retry ? (
        <Button
          variant="secondary"
          compact
          disabled={busy !== undefined}
          aria-busy={busy === "retry"}
          onClick={() => onAct(entry, "retry")}
          aria-label={`Retry PR #${entry.pr_number} in the merge queue`}
        >
          {busy === "retry" ? "Retrying…" : "Retry"}
        </Button>
      ) : null}
    </>
  );
}
