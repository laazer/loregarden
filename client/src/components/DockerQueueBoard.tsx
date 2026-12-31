/**
 * The machine-capacity queue, drawn the way the lane board draws the agent queue.
 *
 * This is the second pool on the machine. The lanes beside it ration how many
 * agents run at once; this rations the CPU and memory their test runs, builds
 * and containers take. Every lease is charged to the host pool, and a docker
 * claim to the docker pool as well. The question is the same shape — what is
 * occupied, what is behind it, and how long until my turn. So it uses the same
 * vocabulary: the holders across the top, one line counting the free slots,
 * and the line waiting underneath. Free slots are counted rather than drawn —
 * a card per empty slot pushed the line below the fold.
 *
 * **One shared queue, not one per slot.** That is the real difference from the
 * lane board and the reason the waiting list sits below the grid rather than
 * inside each slot. A lane is a serial pipeline, so position 3 in lane 1 cannot
 * start in lane 2. Capacity is a single shared line: the next claim starts
 * wherever room appears, and drawing a queue under each slot would imply a
 * choice of line that does not exist.
 *
 * **Slots are the host pool's lease ceiling, not physical hardware.** A lease
 * books one whichever pool it claims from, except a nested lease (it runs in
 * its parent's) and an agent run's standing claim, which book none. A claim also has to fit on cpus and memory — and
 * a docker claim on the Docker VM's smaller pool too — so a slot being free does
 * not by itself mean the next waiter can start, which is why the head of the
 * queue shows what it is waiting for rather than just its position.
 */

import { type ReactNode } from "react";
import { Link } from "react-router-dom";

import type {
  CapacityPoolSummary,
  DockerCapacityStatus,
  DockerLeaseRow,
} from "../api/dockerTypes";
import { LoadFailed } from "./garden/GardenState";
import { StaleReadNotice } from "./ui/StaleReadNotice";
import { useLeaseRelease } from "../hooks/useLeaseRelease";
import { ticketPath } from "../lib/appNavigation";
import {
  describeChildCost,
  describeCost,
  describeLikely,
  describePool,
  describeShortfall,
  describeWait,
  formatCpus,
  formatDuration,
  formatLeases,
  formatMemory,
  holderStatus,
  holderTiming,
  liveChildren,
  overtimeNote,
  topLevelHolders,
} from "../lib/capacityLease";
import { DockerLeaseReleaseDialog } from "./DockerLeaseReleaseDialog";
import { Button } from "./ui/Button";
import { CapacityMeter } from "./ui/CapacityMeter";
import { WhyDialog } from "./ui/WhyDialog";
import "./DockerQueueBoard.css";

/** When a waiter is expected to start: the figure, and how far off it may be. */
function WaitForecast({ row }: { row: DockerLeaseRow }) {
  const likely = describeLikely(row);
  return (
    <div className="queue-lane-item-timing">
      <span>{describeWait(row)}</span>
      {likely ? <span>{likely}</span> : null}
    </div>
  );
}

/**
 * One pool's three meters, named for the pool. The pools nest — docker claims are
 * charged to the machine too — so they are drawn as two rows, not summed.
 */
function PoolMeters({
  title,
  summary,
  leasesLabel,
}: {
  title: string;
  summary: CapacityPoolSummary;
  leasesLabel: string;
}) {
  const { ceiling, in_use: inUse } = summary;
  return (
    <section className="docker-board-pool" aria-label={title}>
      <div className="docker-board-meters">
        <CapacityMeter
          label={`${title} CPU`}
          used={inUse.cpus}
          external={summary.external_cpus}
          externalLabel="outside the ledger"
          total={ceiling.cpus}
          format={formatCpus}
        />
        <CapacityMeter
          label={`${title} memory reserved`}
          used={inUse.memory_mb}
          total={ceiling.memory_mb}
          format={formatMemory}
        />
        <CapacityMeter
          label={`${title} ${leasesLabel}`}
          used={inUse.leases}
          total={ceiling.leases}
          format={formatLeases}
        />
      </div>
    </section>
  );
}

/**
 * What is running, then where, then — quietly — which process. The raw label
 * repeated the worktree inside the branch name; the server splits it, and the
 * worktree only appears when it says something the branch does not.
 */
function HolderIdentity({
  row,
  titleClass,
  detail,
}: {
  row: DockerLeaseRow;
  titleClass: string;
  /** What it costs, on the same line as where it runs — one line, not three. */
  detail: string;
}) {
  const { what, branch, worktree, pid } = row.holder;
  return (
    <>
      <div className={titleClass} title={row.holder_label}>
        {what || "unlabelled"}
      </div>
      <div className="docker-holder-where">
        {branch ? <span className="docker-holder-branch">{branch}</span> : null}
        {worktree ? <span className="docker-holder-worktree">in {worktree}</span> : null}
        <span>{detail}</span>
        {pid ? <span className="docker-holder-pid">pid {pid}</span> : null}
      </div>
    </>
  );
}

/**
 * Where to go from a lease, and how to end it. The ticket link only exists
 * when the lease names one (a stage's lease names its run, which the server
 * resolves to the run's ticket); most ad-hoc leases name neither.
 */
function LeaseActions({
  row,
  pending,
  omitLink = false,
  onEnd,
}: {
  row: DockerLeaseRow;
  pending: boolean;
  /**
   * For a child drawn inside its parent's card: the parent already links the
   * ticket both of them belong to, and a second copy of that link is a
   * duplicate destination in a row with no width to spare.
   */
  omitLink?: boolean;
  onEnd: (row: DockerLeaseRow) => void;
}) {
  const waiting = row.status === "waiting";
  // The branch makes the name unique: a line of seven is mostly "pre-push
  // client-tests", and seven identical button names cannot be told apart.
  const what = `${row.holder.what || "unlabelled lease"}${row.holder.branch ? ` on ${row.holder.branch}` : ""}`;
  return (
    <div className="docker-lease-actions">
      {row.ticket_id && !omitLink ? (
        <Link
          className="docker-lease-link"
          to={ticketPath(row.ticket_id, row.agent_run_id ? "timeline" : "diff")}
        >
          {row.agent_run_id ? "Open run" : "Open ticket"}
        </Link>
      ) : null}
      <Button
        variant="secondary"
        compact
        disabled={pending}
        aria-label={`${waiting ? "Drop from line" : "Release"}: ${what}`}
        onClick={() => onEnd(row)}
      >
        {pending ? "Ending…" : waiting ? "Drop" : "Release"}
      </Button>
    </div>
  );
}

/**
 * How far a holder has got, as its command last reported: a pre-push suite's
 * step, and inside a test runner a bar of how many of how many. A command that
 * never reports shows nothing here — its card still says how long it has run.
 */
function HolderProgress({ row }: { row: DockerLeaseRow }) {
  const { progress } = row;
  if (!progress) return null;
  const { done, total } = progress;
  const fraction = done !== null && total ? Math.min(1, done / total) : null;
  return (
    <div className="docker-slot-progress" data-testid={`docker-progress-${row.lease_id}`}>
      <div className="docker-slot-progress-step" title={progress.summary}>
        {progress.summary}
      </div>
      {fraction !== null ? (
        <div
          className="docker-slot-progress-track"
          role="progressbar"
          aria-label={`${row.holder.what || "lease"}: ${progress.step}`}
          aria-valuemin={0}
          aria-valuemax={total ?? 0}
          aria-valuenow={done ?? 0}
        >
          <div className="docker-slot-progress-fill" style={{ transform: `scaleX(${fraction})` }} />
        </div>
      ) : null}
    </div>
  );
}

/**
 * One gate's claim, drawn inside the card of the run parent it draws on.
 *
 * It is a row rather than a card of its own because the grid implies peers: a
 * 0.5-cpu parent drawn beside its 1.0-cpu child reads as 1.5 cpu of machine to
 * anyone adding the cards up, when the truth is 1.0 with half of it already
 * booked by the parent. Its Release keeps its own aria-label, and sits after
 * the parent's in DOM order so tab order follows the nesting.
 */
function ChildLeaseRow({
  row,
  pending,
  onEnd,
}: {
  row: DockerLeaseRow;
  pending: boolean;
  onEnd: (row: DockerLeaseRow) => void;
}) {
  return (
    <li className="docker-child-lease" data-testid={`docker-child-${row.lease_id}`}>
      <div className="docker-child-copy">
        <span className="docker-child-what" title={row.holder_label}>
          {row.holder.what || "unlabelled"}
        </span>
        <span className="docker-child-cost">{describeChildCost(row)}</span>
      </div>
      <LeaseActions row={row} pending={pending} omitLink onEnd={onEnd} />
    </li>
  );
}

function HolderSlot({
  row,
  childLeases,
  pending,
  pendingId,
  onEnd,
}: {
  row: DockerLeaseRow;
  /** Leases drawing on this one, drawn inside this card rather than beside it. */
  childLeases: readonly DockerLeaseRow[];
  pending: boolean;
  pendingId: string | null;
  onEnd: (row: DockerLeaseRow) => void;
}) {
  const status = holderStatus(row, childLeases);
  // A child the board cannot place is a ledger fault, and a fault that renders
  // as nothing is the one kind nobody ever reports.
  const stranded = row.parent_lease_id !== null;
  const overtime = overtimeNote(row, childLeases);
  return (
    <div className="queue-slot queue-slot--busy" data-testid={`docker-slot-${row.lease_id}`}>
      <div className="queue-slot-head">
        <span className="queue-slot-dot" aria-hidden />
        <span className="queue-slot-name">
          {stranded ? "nested · parent not on the board" : describePool(row)}
        </span>
        <span className="queue-slot-badge" data-run-status={status}>
          {status}
        </span>
      </div>
      <div className="queue-slot-body">
        <HolderIdentity
          row={row}
          titleClass="queue-slot-title"
          detail={`${describeCost(row)}${row.compose_project ? ` · ${row.compose_project}` : ""}`}
        />
        <PriorityNote row={row} />
        {row.last_probe_error ? (
          <div className="docker-slot-probe">
            <span className="docker-slot-error">Could not check on it</span>
            <WhyDialog
              label={`Why ${row.holder.what || "this holder"} could not be checked`}
              title="Could not check on it"
              subtitle={row.holder.what}
            >
              <p className="why-recorded">{row.last_probe_error}</p>
            </WhyDialog>
          </div>
        ) : null}
        <HolderProgress row={row} />
        {row.activity?.looks_hung ? (
          <div className="docker-slot-error">
            no CPU or progress for {formatDuration(row.activity.idle_seconds)}
          </div>
        ) : null}
        {overtime ? <div className="docker-slot-overtime">{overtime}</div> : null}
        <div className="docker-slot-foot">
          <span className="docker-slot-expiry">
            {holderTiming(row, status === "reserved, idle")}
          </span>
          <LeaseActions row={row} pending={pending} onEnd={onEnd} />
        </div>
        {childLeases.length > 0 ? (
          <ul className="docker-child-leases">
            {childLeases.map((child) => (
              <ChildLeaseRow
                key={child.lease_id}
                row={child}
                // One confirm, one release: the parent's cascade ends every
                // child under it, so a child's button left live during its
                // parent's release is a second confirm for a lease already ending.
                pending={pendingId === child.lease_id || pendingId === row.lease_id}
                onEnd={onEnd}
              />
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

/**
 * The free slots, as one line rather than a card each. Six identical "Free
 * slot" cards pushed the waiting line — what the operator came to see — below
 * the fold. When the head of the line still cannot start, the line says why:
 * a slot is one of three things a claim needs, so free slots beside a stalled
 * line must not read as room.
 */
function FreeSlots({
  free,
  ceiling,
  blockedBy,
}: {
  free: number;
  ceiling: number;
  blockedBy: string | null;
}) {
  const count = free === 0 ? `All ${ceiling} slots held` : `${free} of ${ceiling} slots free`;
  return (
    <div className="docker-free-slots" data-testid="docker-free-slots">
      <span className="docker-free-slots-count">{count}</span>
      {free > 0 && blockedBy ? (
        <span className="docker-free-slots-note">— no room yet: the next claim {blockedBy}</span>
      ) : null}
    </div>
  );
}

/**
 * How long a waiter has queued, and whether it is still asking. Age alone
 * cannot tell a stuck waiter from a patient one at the back of a long line;
 * a waiter that stopped polling has most likely lost its process, and the
 * sweep drops it at `drops_in_seconds` unless it polls again.
 */
function WaitingAge({ row }: { row: DockerLeaseRow }) {
  if (row.waiting_seconds === null) return null;
  return (
    <span className="docker-waiting-age">
      waiting {formatDuration(row.waiting_seconds)}
      {row.poll_stalled ? (
        <span className="docker-waiting-stalled" data-testid={`docker-stalled-${row.lease_id}`}>
          {" "}
          · no poll for {formatDuration(row.last_seen_seconds_ago ?? 0)}
          {row.drops_in_seconds !== null
            ? `, dropped in ${formatDuration(row.drops_in_seconds)} unless it polls`
            : ""}
        </span>
      ) : null}
    </span>
  );
}

/**
 * Why a lease was put ahead of the line. A jump nobody can explain reads as
 * the ledger misbehaving, so the reason is shown wherever the lease is.
 */
function PriorityNote({ row }: { row: DockerLeaseRow }) {
  if (!row.priority_reason) return null;
  return (
    <div className="docker-priority-note" data-testid={`docker-priority-${row.lease_id}`}>
      Prioritized: {row.priority_reason}
    </div>
  );
}

/** What a slot above the board gets: the board's own confirm-and-release. */
export interface LeaseEnding {
  onEnd: (row: DockerLeaseRow) => void;
  pendingId: string | null;
}

export function DockerQueueBoard({
  status,
  error,
  loading,
  headerSlot,
  attention,
  meters,
  onChanged,
}: {
  status: DockerCapacityStatus | null;
  error: unknown;
  loading: boolean;
  headerSlot?: ReactNode;
  /**
   * Drawn above the meters in every state, and handed the board's release, so
   * a lease ended from there goes through the same confirm as its card.
   */
  attention?: (ending: LeaseEnding) => ReactNode;
  /** More meters after the two pools' (the disk's, on the Machine page). */
  meters?: ReactNode;
  /** Re-read the ledger: after the board changed it, or after a failed read. */
  onChanged: () => Promise<unknown>;
}) {
  const { confirming, setConfirming, pendingId, confirm } = useLeaseRelease(status, onChanged);
  const attentionBand = attention?.({ onEnd: setConfirming, pendingId }) ?? null;

  // The board owns the main area now, so it owns the states the rail used to
  // cover: a first read still in flight, a read that failed, and a ledger that
  // is switched off. A failed read and an idle pool are kept apart — they are
  // indistinguishable if you only check whether the lists came back empty.
  if (!status) {
    return (
      <div className="queue-panel">
        <div className="queue-panel-head">
          <div className="queue-panel-title">Machine capacity</div>
          {headerSlot}
        </div>
        {attentionBand}
        {meters}
        {loading ? (
          <div className="queue-idle" role="status">Reading the ledger…</div>
        ) : (
          <LoadFailed line what="The capacity ledger" error={error} onRetry={onChanged} />
        )}
      </div>
    );
  }

  if (!status.enabled) {
    return (
      <div className="queue-panel">
        <div className="queue-panel-head">
          <div className="queue-panel-title">Machine capacity</div>
          {headerSlot}
        </div>
        {attentionBand}
        {meters}
        <div className="queue-idle">
          The capacity ledger is switched off. Nothing is being tracked or limited.
        </div>
      </div>
    );
  }

  const { host, holders, waiting } = status;

  const topLevel = topLevelHolders(holders);

  // Slots are the host pool's lease ceiling. Free slots come from the pool's
  // own booked count, not from the holder list: a nested lease or an agent
  // run's standing claim is a holder that books no slot, so subtracting holders
  // would hide a free slot for each of them.
  // An unmeasured ceiling has no slot count to draw, so the grid is skipped
  // entirely rather than rendered as zero slots — which would read as "the
  // machine is full" when it means "nobody has looked".
  const slotCeiling = host.ceiling.leases;
  const freeSlots = Math.max(0, slotCeiling - host.in_use.leases);
  const headBlockedBy = status.head_shortfall?.length
    ? describeShortfall(status.head_shortfall)
    : null;

  return (
    <div className="queue-panel">
      <div className="queue-panel-head">
        <div className="queue-panel-title">Machine capacity</div>
        {headerSlot}
        <div className="docker-board-summary">
          {slotCeiling > 0
            ? `${host.in_use.leases} of ${slotCeiling} slots held · ${waiting.length} waiting`
            : "Capacity not measured"}
        </div>
      </div>

      {error ? (
        <StaleReadNotice
          lead="This may be out of date: the last re-read failed."
          error={error}
          fallback="The ledger gave no answer."
        />
      ) : null}
      {attentionBand}

      <PoolMeters title="Machine" summary={host} leasesLabel="slots" />
      <PoolMeters title="Docker" summary={status} leasesLabel="leases" />
      {meters}

      {holders.length > 0 ? (
        <div className="queue-slot-grid docker-holder-grid" data-testid="docker-slot-grid">
          {topLevel.map((row) => (
            <HolderSlot
              key={row.lease_id}
              row={row}
              childLeases={liveChildren(row, holders)}
              pending={pendingId === row.lease_id}
              pendingId={pendingId}
              onEnd={setConfirming}
            />
          ))}
        </div>
      ) : null}
      {slotCeiling > 0 ? (
        <FreeSlots free={freeSlots} ceiling={slotCeiling} blockedBy={headBlockedBy} />
      ) : null}

      <div className="queue-section-head">
        <div className="queue-section-title">Waiting for capacity ({waiting.length})</div>
        {/* One line, not one per slot: capacity is a single pool, so the next
            claim starts wherever room appears. */}
        <div className="queue-section-hint">
          One shared line, in order. Prioritized claims go first, with their reason; an
          agent&apos;s small claim may go first when the head would not wait for it
        </div>
      </div>

      {waiting.length === 0 ? (
        <div className="queue-idle">
          {holders.length === 0
            ? "Nothing is holding machine capacity, and nobody is queued for it."
            : "Nobody is queued — the next claim starts immediately if it fits."}
        </div>
      ) : (
        <div className="docker-queue-list">
          {waiting.map((row, index) => (
            <div
              className="queue-lane-item"
              key={row.lease_id}
              data-testid={`docker-waiting-${row.lease_id}`}
            >
              <span className="queue-lane-item-position">{row.position ?? "?"}</span>
              <div className="queue-lane-item-copy">
                <HolderIdentity
                  row={row}
                  titleClass="queue-lane-item-title"
                  detail={`${describePool(row)} · ${describeCost(row)}`}
                />
                <PriorityNote row={row} />
                {index === 0 && headBlockedBy ? (
                  <div className="docker-queue-head-reason" data-testid="docker-head-reason">
                    Waiting: {headBlockedBy}
                  </div>
                ) : null}
              </div>
              <div className="docker-waiting-side">
                <WaitForecast row={row} />
                <WaitingAge row={row} />
              </div>
              <LeaseActions
                row={row}
                pending={pendingId === row.lease_id}
                onEnd={setConfirming}
              />
            </div>
          ))}
        </div>
      )}

      <DockerLeaseReleaseDialog
        lease={confirming}
        childCount={confirming ? liveChildren(confirming, holders).length : 0}
        inFlight={confirming !== null && pendingId === confirming.lease_id}
        onClose={() => setConfirming(null)}
        onConfirm={(reason) => void confirm(reason)}
      />
    </div>
  );
}
