import { Link } from "react-router-dom";

import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { machinePath } from "../../lib/appNavigation";
import { describeError } from "../../state/toastStore";
import { liveEntries, stoppedEntries, useMergeQueueOverview } from "../mergeQueue/useMergeQueueOverview";
import { useMergeQueueActions } from "../mergeQueue/useMergeQueueActions";
import { QuietQueues, WorkspaceQueue } from "../mergeQueue/WorkspaceQueue";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { LoadFailed, NothingYet } from "../garden/GardenState";

/** "2 in line · 3 failed": the failures are what "is anything stuck?" asks about. */
function standing(inLine: number, stopped: number): string {
  return stopped > 0 ? `${inLine} in line · ${stopped} failed` : `${inLine} in line`;
}

/**
 * Home's landing question: "what is about to reach main, and is anything stuck?"
 *
 * A tree for each workspace with something in line or stopped, because each has
 * a queue of its own; the rest stand small beneath, with what they landed today.
 */
export function HomeLanding({ now, onOpenTicket }: { now: Date; onOpenTicket: (ticketId: string) => void }) {
  const overview = useMergeQueueOverview();
  const queues = overview.data?.queues ?? [];
  const line = liveEntries(queues);
  const fallen = stoppedEntries(queues);
  const rows = [...line, ...fallen];
  const busy = queues.filter((queue) => liveEntries([queue]).length + stoppedEntries([queue]).length > 0);
  const actions = useMergeQueueActions(rows, "Home");
  const failure = usePolledReadFailure(overview, "merge-queue-overview", queues.length > 0);

  let body;
  if (failure.blocking) {
    body = (
      <LoadFailed line what="The merge queue" error={failure.blocking.error} onRetry={overview.refetch} />
    );
  } else if (overview.isPending) {
    body = <PaneSkeleton variant="list" rows={1} label="Loading the merge queue…" />;
  } else {
    body = (
      <div className="home-orchard">
        {busy.map((queue) => (
          <WorkspaceQueue
            key={queue.workspace_slug}
            queue={queue}
            fallen={stoppedEntries([queue])}
            now={now}
            actions={actions}
            onOpenTicket={onOpenTicket}
          />
        ))}
        <QuietQueues queues={queues.filter((queue) => !busy.includes(queue))} now={now} />
        {queues.length === 0 ? <NothingYet line title="Nothing has been through the merge queue yet" action={null} /> : null}
      </div>
    );
  }

  return (
    <section className="home-section" aria-labelledby="home-landing">
      <div className="home-section-head">
        <h2 id="home-landing">Landing on main</h2>
        <span className="home-section-count">{overview.data ? standing(line.length, fallen.length) : "…"}</span>
        <Link className="home-section-link" to={`${machinePath("lanes")}#merge-queue`}>
          Merge queue →
        </Link>
      </div>
      {failure.stale ? (
        <p className="home-empty home-empty--error" role="status">
          This may be out of date: the last re-read failed ({describeError(failure.stale.error)}). Retrying.
        </p>
      ) : null}
      {body}
    </section>
  );
}
