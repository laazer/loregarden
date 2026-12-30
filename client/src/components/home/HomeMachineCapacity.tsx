import { Link } from "react-router-dom";

import type { DockerCapacityStatus } from "../../api/dockerTypes";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { useDockerCapacity } from "../../hooks/useDockerCapacity";
import { useLeaseRelease } from "../../hooks/useLeaseRelease";
import { usePicked } from "../../hooks/usePicked";
import { machinePath } from "../../lib/appNavigation";
import {
  describeRoom,
  formatCpus,
  formatMemory,
  holderStatus,
  holderWarning,
  liveChildren,
  topLevelHolders,
  type TicketTitles,
} from "../../lib/capacityLease";
import { DockerLeaseReleaseDialog } from "../DockerLeaseReleaseDialog";
import { CapacityMeter } from "../ui/CapacityMeter";
import { CapacityGarden, MemoryBar } from "./CapacityGarden";
import { HomeHolderRow, HomeWaiterRow } from "./HomeLeaseRow";
import { WaitingBench } from "./WaitingBench";
import { AllClear, LoadFailed } from "../garden/GardenState";
import "./HomeMachineCapacity.css";

/**
 * Home's capacity question: is the machine full, what is filling it, and why is
 * the next claim not starting?
 *
 * Answered in that order: a sentence, the machine as a garden seen from above
 * (planted plots against open ones), and the jobs waiting for some as
 * pots on the bench beside it, the next one saying what it is still short of. Each bed says how much it takes, what it is doing and for which ticket; an earlier
 * side view drew anonymous sprouts and could not be read.
 * Picking a job reads it out below, where it can be opened or ended. Until then
 * only a holder with something wrong is; the beds already say the rest.
 */
export function HomeMachineCapacity({ titles }: { titles: TicketTitles }) {
  const { status, error, loading, reload } = useDockerCapacity();
  const ending = useLeaseRelease(status, reload);
  const { confirming, setConfirming, pendingId, confirm } = ending;

  let body;
  if (!status) {
    body = loading ? (
      <p className="home-empty" role="status">
        Reading the ledger…
      </p>
    ) : (
      <LoadFailed line what="Machine capacity" error={error} onRetry={reload} />
    );
  } else if (!status.enabled) {
    body = (
      <p className="home-empty">The capacity ledger is switched off. Nothing is being tracked or limited.</p>
    );
  } else {
    body = <CapacitySummary status={status} titles={titles} pendingId={pendingId} onEnd={setConfirming} />;
  }

  return (
    <section className="home-section" aria-label="Machine capacity">
      <div className="home-section-head home-capacity-head">
        <div className="home-capacity-heading">
          <h2>Machine capacity</h2>
          {status?.enabled ? (
            <span className="home-section-count">
              <span>{describeRoom(status.host)}</span> · <span>{standing(status)}</span>
            </span>
          ) : (
            <span className="home-section-count">{status || error ? "" : "…"}</span>
          )}
        </div>
        <Link className="home-section-link" to={machinePath("capacity")}>
          Machine →
        </Link>
      </div>
      {status && error ? (
        <StaleReadNotice
          lead="This may be out of date: the last re-read failed."
          error={error}
          fallback="The ledger gave no answer."
        />
      ) : null}
      {body}
      <DockerLeaseReleaseDialog
        lease={confirming}
        childCount={confirming && status ? liveChildren(confirming, status.holders).length : 0}
        inFlight={confirming !== null && pendingId === confirming.lease_id}
        onClose={() => setConfirming(null)}
        onConfirm={(reason) => void confirm(reason)}
      />
    </section>
  );
}

/** "4 jobs · 2 waiting". */
function standing({ holders, waiting }: DockerCapacityStatus): string {
  const jobs = topLevelHolders(holders).length;
  return `${jobs} ${jobs === 1 ? "job" : "jobs"} · ${waiting.length} waiting`;
}

function CapacitySummary({
  status,
  titles,
  pendingId,
  onEnd,
}: {
  status: DockerCapacityStatus;
  titles: TicketTitles;
  pendingId: string | null;
  onEnd: ReturnType<typeof useLeaseRelease>["setConfirming"];
}) {
  const { holders, waiting } = status;
  const tops = topLevelHolders(holders);
  const troubled = tops.find((row) => holderWarning(row, holderStatus(row, liveChildren(row, holders))) !== null);
  const { picked, pick } = usePicked([...tops, ...waiting], (row) => row.lease_id, troubled);
  return (
    <>
      <div className="capacity-scene">
        <CapacityGarden
          host={status.host}
          holders={holders}
          titles={titles}
          pickedId={picked?.lease_id}
          onPick={pick}
        />
        {status.host.ceiling.memory_mb > 0 ? <MemoryBar host={status.host} /> : null}
        <WaitingBench
          waiting={waiting}
          shortfall={status.head_shortfall ?? []}
          titles={titles}
          pickedId={picked?.lease_id}
          onPick={pick}
        />
      </div>
      {/* Docker claims are charged to the machine too, so its own pool only says
          something new while a container holds part of it. */}
      {status.in_use.leases > 0 ? (
        <div className="home-capacity-meters">
          <CapacityMeter label="Docker CPU" used={status.in_use.cpus} total={status.ceiling.cpus} format={formatCpus} />
          <CapacityMeter
            label="Docker mem"
            used={status.in_use.memory_mb}
            total={status.ceiling.memory_mb}
            format={formatMemory}
          />
        </div>
      ) : null}
      {picked ? (
        <ul className="home-leases" aria-label="Picked claim">
          {picked.status === "waiting" ? (
            <HomeWaiterRow row={picked} pendingId={pendingId} onEnd={onEnd} />
          ) : (
            <HomeHolderRow
              row={picked}
              childLeases={liveChildren(picked, holders)}
              pendingId={pendingId}
              onEnd={onEnd}
            />
          )}
        </ul>
      ) : tops.length + waiting.length > 0 ? null : (
        <AllClear line title="No job is using the machine or waiting for it" />
      )}
    </>
  );
}
