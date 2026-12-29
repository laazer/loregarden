import { useQuery } from "@tanstack/react-query";

import { mergeQueueApi, mergeQueueKeys } from "../../api/mergeQueueApi";
import { LandedList, MergeQueueScene } from "../mergeQueue/MergeQueueScene";
import { QUEUE_REFETCH_MS, isFinished, isStopped } from "../mergeQueue/mergeQueueLabels";
import { useMergeQueueActions } from "../mergeQueue/useMergeQueueActions";
import { DAY_MS, landedSince } from "../mergeQueue/useMergeQueueOverview";
import { DashboardSection } from "./DashboardSection";

interface MergeQueueSectionProps {
  workspaceSlug: string;
  now: Date;
}

/**
 * "What is landing on main, and what is the head entry waiting for?"
 *
 * The queue as a tree (`MergeQueueScene`), read one entry at a time. Its name
 * opens its pull request; the head can be withdrawn while that is still safe,
 * and a failed entry names what failed and can be sent back in line.
 */
export function MergeQueueSection({ workspaceSlug, now }: MergeQueueSectionProps) {
  const queue = useQuery({
    queryKey: mergeQueueKeys.queue(workspaceSlug),
    queryFn: () => mergeQueueApi.queue(workspaceSlug),
    refetchInterval: QUEUE_REFETCH_MS,
  });
  const entries = queue.data?.entries ?? [];
  const live = entries.filter((entry) => !isFinished(entry.state));
  // What landed is history; what is in line or stopped is what the operator acts on.
  const landed = entries.filter((entry) => entry.state === "merged");
  const fallen = entries.filter((entry) => isStopped(entry.state));
  const landedToday = queue.data ? landedSince([queue.data], new Date(now.getTime() - DAY_MS)).length : 0;
  const { busy, run } = useMergeQueueActions(entries, "the workspace dashboard");

  return (
    <DashboardSection
      id="wsd-merge-queue"
      title="Merge queue"
      count={queue.data ? `${live.length} in line` : undefined}
      queries={[queue]}
      errorTitle="Could not read the merge queue"
      empty={entries.length === 0}
      emptyMessage={
        <>
          Nothing is landing on main. A tree joins the queue when its pull request is published with auto-merge on, and
          any other pull request when an agent calls <code>loregarden_enqueue_merge</code> with its number; the queue
          then tests it on main&rsquo;s tip and lands exactly what passed.
        </>
      }
      skeletonRows={2}
    >
      <MergeQueueScene
        line={live}
        fallen={fallen}
        landed={landedToday}
        now={now}
        busy={busy}
        onAct={run}
        liveChecks
      />
      <LandedList entries={landed} now={now} />
    </DashboardSection>
  );
}
