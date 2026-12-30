import { MergeQueueOverviewSection } from "../mergeQueue/MergeQueueOverviewSection";
import { QueueDashboard } from "../QueueDashboard";
import { useQueueStatus } from "../../state/QueueStatusContext";
import { peekTicket } from "../../state/ticketPeekStore";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../../api/client";
import { workspacesPath } from "../../lib/appNavigation";
import { PaneSkeleton } from "../ui/PaneSkeleton";

/**
 * Machine's Lanes tab: the agent runs holding a lane, and what waits for one.
 *
 * It was the Queue page. Capacity, Lanes and Disk all answer "what is using
 * this machine?", so they are one page with three tabs rather than two pages
 * in the rail.
 *
 * Queue status (and the socket behind it) lives in the app shell so run
 * notifications reach the inbox from every page; this only renders it.
 *
 * Below the lanes, the merge queue: lanes are what waits for the machine, the
 * merge queue is what waits for main, and both are "what is in line?".
 */
export function MachineLanesView() {
  const { workspaces, workspacesLoading } = useQueueStatus();
  // The same cached read `useQueueStatus` lists from, for why it is empty when it failed.
  const list = useQuery({ queryKey: ["workspaces"], queryFn: api.workspaces });
  const failure = usePolledReadFailure(list, "workspaces", workspaces.length > 0).blocking;

  // The board itself is global; it does not wait on a workspace. The empty
  // state is about having nothing to run, not nothing to show.
  if (workspaces.length) {
    return (
      <div className="machine-lanes">
        <div className="machine-lanes-board">
          <QueueDashboard />
        </div>
        <div className="machine-lanes-merge-queue">
          <MergeQueueOverviewSection onOpenTicket={(ticketId) => peekTicket(ticketId)} />
        </div>
      </div>
    );
  }
  if (failure) return <LoadFailed what="Workspaces" error={failure.error} onRetry={list.refetch} />;
  if (workspacesLoading) return <PaneSkeleton variant="block" label="Loading workspaces…" />;
  return (
    <NothingYet
      title="Agents need a workspace before they can run in a lane"
      action={
        <Link className="btn-primary" to={workspacesPath("workspaces")}>
          Add a workspace
        </Link>
      }
    />
  );
}
