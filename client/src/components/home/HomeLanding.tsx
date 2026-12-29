import { Link } from "react-router-dom";

import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { machinePath } from "../../lib/appNavigation";
import { describeError } from "../../state/toastStore";
import { MergeQueueScene } from "../mergeQueue/MergeQueueScene";
import { DAY_MS, landedSince, liveEntries, stoppedEntries, useMergeQueueOverview } from "../mergeQueue/useMergeQueueOverview";
import { useMergeQueueActions } from "../mergeQueue/useMergeQueueActions";
import { PaneSkeleton } from "../ui/PaneSkeleton";

/** "2 in line · 3 failed": the failures are what "is anything stuck?" asks about. */
function standing(inLine: number, stopped: number): string {
  return stopped > 0 ? `${inLine} in line · ${stopped} failed` : `${inLine} in line`;
}

/**
 * Home's landing question: "what is about to reach main, and is anything stuck?"
 *
 * Every workspace's queue as one tree (`MergeQueueScene`): what is in line hangs
 * from its branch, what failed or timed out lies on the ground, and the bright
 * leaves are what landed today.
 */
export function HomeLanding({ now, onOpenTicket }: { now: Date; onOpenTicket: (ticketId: string) => void }) {
  const overview = useMergeQueueOverview();
  const queues = overview.data?.queues ?? [];
  const line = liveEntries(queues);
  const fallen = stoppedEntries(queues);
  const rows = [...line, ...fallen];
  const landed = landedSince(queues, new Date(now.getTime() - DAY_MS)).length;
  const actions = useMergeQueueActions(rows, "Home");
  const failure = usePolledReadFailure(overview, "merge-queue-overview", rows.length > 0);

  let body;
  if (failure.blocking) {
    body = (
      <p className="home-empty home-empty--error" role="status">
        Couldn&apos;t read the merge queue: {describeError(failure.blocking.error)}. Retrying.
      </p>
    );
  } else if (overview.isPending) {
    body = <PaneSkeleton variant="list" rows={1} label="Loading the merge queue…" />;
  } else {
    body = (
      <MergeQueueScene
        line={line}
        fallen={fallen}
        landed={landed}
        now={now}
        busy={actions.busy}
        onAct={actions.run}
        onOpenTicket={onOpenTicket}
        liveChecks={false}
      />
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
