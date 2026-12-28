/**
 * Host capacity and the docker pool: two queues over one global FIFO line
 * (spec R5.2; `services/capacity/docker_board.py`).
 *
 * Rows are split by `lease.pool`. `head_shortfall` is the server's own answer
 * for the line's head, rendered as served; saying what a claim waits behind is
 * lg-machine-resource-2481's. No machine load is read here (spec R8): load is
 * `machine.ts`'s, so a load sweep leaves these queues unchanged.
 */

import type {
  CapacityPool,
  CapacityShortfall,
  DockerCapacityStatus,
  DockerLeaseRow,
} from "../../api/dockerTypes";
import {
  computedQueue,
  promoteOverdue,
  readMeta,
  unavailableQueue,
  unavailableReasonOf,
  wholeSeconds,
  type QueueIdentity,
  type ReadMeta,
} from "./sourceRead";
import { MEASURED_PEAKS } from "./thresholds";
import type { DrawableQueue, ItemLink, ItemState, QueueItem, SourceRead } from "./types";

const POOL_IDENTITY: Readonly<Record<CapacityPool, QueueIdentity>> = {
  host: { id: "capacity:host", label: "Host capacity", source: "capacity" },
  docker: { id: "capacity:docker", label: "Docker pool", source: "capacity" },
};
const POOLS: readonly CapacityPool[] = ["host", "docker"];
const LEDGER_DISABLED = "capacity ledger disabled";

function waiterState(lease: DockerLeaseRow): ItemState {
  if (lease.poll_stalled) return "blocked";
  if (lease.priority_reason !== null) return "expedited";
  return promoteOverdue("queued", lease.waiting_seconds);
}

function leaseState(lease: DockerLeaseRow, unverifiable: ReadonlySet<string>): ItemState {
  const status: string = lease.status;
  if (status === "waiting") return waiterState(lease);
  if (status === "held") return unverifiable.has(lease.lease_id) ? "blocked" : "running";
  if (status === "orphaned") return "blocked";
  if (status === "released") return "passed";
  return "unknown";
}

function leaseAge(lease: DockerLeaseRow): number | null {
  const seconds = lease.status === "held" ? lease.held_seconds : lease.waiting_seconds ?? lease.held_seconds;
  return seconds === null ? null : wholeSeconds(seconds);
}

function leaseItem(lease: DockerLeaseRow, unverifiable: ReadonlySet<string>): QueueItem {
  const links: ItemLink[] = [{ kind: "claim", leaseId: lease.lease_id }];
  if (lease.ticket_id !== null) links.push({ kind: "ticket", ticketId: lease.ticket_id, externalId: null });
  return {
    id: `lease:${lease.lease_id}`,
    label: lease.holder.what || lease.holder_label,
    kind: "lease",
    state: leaseState(lease, unverifiable),
    ageSeconds: leaseAge(lease),
    links,
  };
}

function byPosition(a: DockerLeaseRow, b: DockerLeaseRow): number {
  return (a.position ?? Number.POSITIVE_INFINITY) - (b.position ?? Number.POSITIVE_INFINITY);
}

function describeShortfall(shortfall: CapacityShortfall[] | null): string {
  if (shortfall === null) return "unknown";
  if (shortfall.length === 0) return "fits; about to start";
  return shortfall
    .map((s) => `short of ${s.resource} in ${s.pool} pool: needs ${s.needed}, ${s.free} free`)
    .join("; ");
}

function headReason(status: DockerCapacityStatus, lineHead: DockerLeaseRow | undefined, pool: CapacityPool): string {
  if (lineHead === undefined || lineHead.pool === pool) return describeShortfall(status.head_shortfall);
  return `behind the line's head (${lineHead.holder.what}, ${lineHead.pool} pool)`;
}

function poolQueue(status: DockerCapacityStatus, pool: CapacityPool, meta: ReadMeta): DrawableQueue {
  const unverifiable = new Set(status.unverifiable.map((u) => u.lease_id));
  const summary = pool === "host" ? status.host : status;
  const lineHead = [...status.waiting].sort(byPosition)[0];
  const waiting = status.waiting
    .filter((lease) => lease.pool === pool)
    .sort(byPosition)
    .map((lease) => leaseItem(lease, unverifiable));
  const holders = status.holders.filter((lease) => lease.pool === pool).map((lease) => leaseItem(lease, unverifiable));
  const ceilingLeases = summary.ceiling.leases;
  const shortOfSomething = Array.isArray(status.head_shortfall) && status.head_shortfall.length > 0;
  return computedQueue(POOL_IDENTITY[pool], meta, {
    depth: waiting.length,
    held: holders.length,
    capacity: ceilingLeases,
    peak: MEASURED_PEAKS.capacityWaiting,
    items: [...holders, ...waiting],
    counted: waiting,
    head: waiting[0] ?? null,
    headReason: headReason(status, lineHead, pool),
    retrying: false,
    full: (waiting.length > 0 && shortOfSomething) || (ceilingLeases > 0 && summary.in_use.leases >= ceilingLeases),
  });
}

export function capacityQueues(read: SourceRead<DockerCapacityStatus>, now: number): DrawableQueue[] {
  const meta = readMeta(read, now);
  const status = read.data;
  if (status === undefined) {
    return POOLS.map((pool) => unavailableQueue(POOL_IDENTITY[pool], meta, unavailableReasonOf(read)));
  }
  if (!status.enabled) return POOLS.map((pool) => unavailableQueue(POOL_IDENTITY[pool], meta, LEDGER_DISABLED));
  return POOLS.map((pool) => poolQueue(status, pool, meta));
}
