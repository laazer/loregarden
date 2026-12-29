import { useId } from "react";
import { Link } from "react-router-dom";

import type { MergeQueueEntry, MergeQueueView } from "../../api/mergeQueueApi";
import { workspaceDashboardPath } from "../../lib/appNavigation";
import { canopyLeaves } from "../../lib/gardenPlant";
import { LEAF } from "./LandingTree";
import { MergeQueueScene } from "./MergeQueueScene";
import { DAY_MS, landedSince, liveEntries } from "./useMergeQueueOverview";
import type { MergeQueueActions } from "./useMergeQueueActions";
import "./WorkspaceQueue.css";

function landedToday(queue: MergeQueueView, now: Date): number {
  return landedSince([queue], new Date(now.getTime() - DAY_MS)).length;
}

/**
 * One workspace's queue as its own framed tree, with its name on it. Queues
 * never share a tree: a pull request only ever waits behind its own workspace's.
 */
export function WorkspaceQueue({
  queue,
  fallen,
  now,
  actions,
  onOpenTicket,
}: {
  queue: MergeQueueView;
  /** The stopped entries this surface shows; Home leaves withdrawals out. */
  fallen: readonly MergeQueueEntry[];
  now: Date;
  actions: MergeQueueActions;
  onOpenTicket: (ticketId: string) => void;
}) {
  const headingId = useId();
  const line = liveEntries([queue]);
  return (
    <div role="group" aria-labelledby={headingId}>
      <MergeQueueScene
        sign={
          <h3 id={headingId} className="mq-sign">
            <Link to={workspaceDashboardPath(queue.workspace_slug)}>{queue.workspace_slug}</Link>
            {/* ux-ok: an empty line is said on the branch. */}
            {line.length ? <span className="mq-section-count"> {line.length} in line</span> : null}
          </h3>
        }
        line={line}
        fallen={fallen}
        landed={landedToday(queue, now)}
        now={now}
        busy={actions.busy}
        onAct={actions.run}
        onOpenTicket={onOpenTicket}
        liveChecks={false}
      />
    </div>
  );
}

const CROWN = { x: 50, y: 40 };

/** The queues with nothing in line: a small tree each, named, with a bright leaf per landing today. */
export function QuietQueues({ queues, now }: { queues: readonly MergeQueueView[]; now: Date }) {
  if (queues.length === 0) return null;
  return (
    <ul className="garden-scene mq-grove" aria-label="Workspaces with nothing in line">
      {queues.map((queue) => {
        const landed = landedToday(queue, now);
        return (
          <li key={queue.workspace_slug}>
            <svg className="mq-grove-tree" viewBox="0 0 100 98" aria-hidden focusable="false">
              <path className="mq-grove-trunk" d="M38 98 C 46 92, 47 80, 46 60 L 54 60 C 53 80, 54 92, 62 98 Z" />
              <circle className="landing-tree-shade" cx={CROWN.x} cy={CROWN.y} r="33" />
              {canopyLeaves(46, CROWN, 32, 46).map((leaf, index) => (
                <path
                  key={index}
                  className="landing-tree-foliage"
                  data-tone={index % 3}
                  d={LEAF}
                  transform={`translate(${leaf.x} ${leaf.y}) rotate(${index * 137.508})`}
                />
              ))}
              {canopyLeaves(landed, CROWN, 30).map((leaf, index) => (
                <path
                  key={index}
                  className="landing-tree-leaf"
                  d={LEAF}
                  transform={`translate(${leaf.x} ${leaf.y}) rotate(${leaf.turn}) scale(0.6)`}
                />
              ))}
            </svg>
            <div className="mq-grove-words">
              <Link title={queue.workspace_slug} to={workspaceDashboardPath(queue.workspace_slug)}>
                {queue.workspace_slug}
              </Link>
              <span>{landed ? `${landed} landed in 24h` : "Nothing in 24h"}</span>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
