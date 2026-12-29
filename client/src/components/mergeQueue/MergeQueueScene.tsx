import type { ReactNode } from "react";

import type { MergeQueueEntry } from "../../api/mergeQueueApi";
import { usePicked } from "../../hooks/usePicked";
import { formatRelativeAge } from "../../lib/timestamps";
import { LandingTree } from "./LandingTree";
import { EntryName, MergeQueueCard, type ActOnEntry } from "./MergeQueueCard";
import type { QueueAction } from "./useMergeQueueActions";

/**
 * A merge queue, wherever one is shown (Home, Lanes, a workspace's dashboard):
 * the tree, and the one entry being read under it.
 *
 * Until the reader picks, that is the first failure, because "is anything
 * stuck?" is the half of the question that needs an answer; then the head.
 * Entries are never listed in full: this is the only way to show a queue.
 */
export function MergeQueueScene({
  sign,
  line,
  fallen,
  landed,
  now,
  busy,
  onAct,
  onOpenTicket,
  liveChecks,
}: {
  /** Whose queue this is, where a page shows several. */
  sign?: ReactNode;
  line: readonly MergeQueueEntry[];
  /** Stopped entries; a withdrawal among them is never the one read out first. */
  fallen: readonly MergeQueueEntry[];
  /** Pull requests landed in the last 24 hours. */
  landed: number;
  now: Date;
  busy: ReadonlyMap<string, QueueAction>;
  onAct: ActOnEntry;
  onOpenTicket?: (ticketId: string) => void;
  liveChecks: boolean;
}) {
  const failed = fallen.find((entry) => entry.state !== "withdrawn");
  const { picked, pick } = usePicked([...line, ...fallen], (entry) => entry.id, failed ?? line[0]);
  return (
    <div className="mq-scene">
      {sign}
      <LandingTree line={line} fallen={fallen} landed={landed} pickedId={picked?.id} onPick={pick} />
      {picked ? (
        <MergeQueueCard
          entry={picked}
          now={now}
          busy={busy.get(picked.id)}
          onAct={onAct}
          onOpenTicket={onOpenTicket}
          liveChecks={liveChecks}
        />
      ) : null}
    </div>
  );
}

/** What has landed lately, folded: a name, a number and an age, one line each. */
export function LandedList({
  entries,
  now,
  onOpenTicket,
}: {
  entries: readonly MergeQueueEntry[];
  now: Date;
  onOpenTicket?: (ticketId: string) => void;
}) {
  if (entries.length === 0) return null;
  return (
    <details className="mq-landed">
      <summary>Landed recently ({entries.length})</summary>
      <ul className="mq-landed-list">
        {entries.map((entry) => (
          <li key={entry.id}>
            <EntryName entry={entry} onOpenTicket={onOpenTicket} />
            <a className="mq-id" href={entry.pr_url} target="_blank" rel="noreferrer">
              #{entry.pr_number}
            </a>
            <span className="mq-where">{formatRelativeAge(entry.state_changed_at, now) || "just now"}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
