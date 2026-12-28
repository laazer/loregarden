// kept-for: lg-hive-office-2782 - Machine page queue strip is the first caller of this pure model
/**
 * Every queue on this machine as one list a renderer can draw: lanes, host
 * capacity, the docker pool, each workspace's merge queue, dependency waits
 * and the inbox. Pure: no fetch, no clock (`now` is an argument), no module
 * state, so the Machine strip and the Hive floor cannot disagree.
 *
 * Queues GPU jobs, Docker pods, rate limits, dead letters and a network queue
 * are not drawn, because nothing measures them; `undrawn` lists each with the
 * data it would need.
 */

import { capacityQueues } from "./capacity";
import { dependencyWaitsQueue } from "./dependencyWaits";
import { inboxQueue } from "./inbox";
import { laneQueues } from "./lanes";
import { machineLevel } from "./machine";
import { mergeQueues } from "./mergeQueue";
import type { QueueScene, QueueSceneReads } from "./types";
import { UNDRAWN_QUEUES } from "./undrawn";

/** `now` and every `readAt` are epoch milliseconds; every age in the scene is whole seconds. */
export function buildQueueScene(reads: QueueSceneReads, now: number): QueueScene {
  return {
    queues: [
      ...laneQueues(reads.lanes, now),
      ...capacityQueues(reads.capacity, now),
      ...mergeQueues(reads.merge, now),
      dependencyWaitsQueue(reads.dependencyWaits, now),
      inboxQueue(reads.inbox, now),
    ],
    machine: machineLevel(reads.capacity, reads.disk),
    undrawn: UNDRAWN_QUEUES,
  };
}
