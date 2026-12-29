import type { CapacityShortfall, DockerLeaseRow } from "../../api/dockerTypes";
import {
  describeStillNeeded,
  describeWait,
  formatCpus,
  jobActivity,
  jobSubject,
  type TicketTitles,
} from "../../lib/capacityLease";
import { GardenCrop } from "../garden/GardenCrop";
import { Button } from "../ui/Button";
import "./WaitingBench.css";

/** A pot is as big as the cpu it needs, up to what the bench is deep enough for. */
function potSize(cpus: number): number {
  return 32 + Math.min(cpus, 4) * 7;
}

/** A clay pot from above, its plant spreading past the rim. */
function Pot({ row }: { row: DockerLeaseRow }) {
  const size = potSize(row.cpus);
  return (
    <span className="bench-pot" style={{ width: size, height: size }} aria-hidden>
      <GardenCrop seed={row.lease_id} wilted={row.poll_stalled} />
    </span>
  );
}

/**
 * Jobs that do not fit yet: potted plants on the bench beside the garden, along
 * it where the garden runs across and down it where the garden runs down. The
 * next one is at the front and says what it is still short of; the rest are
 * quiet behind it, because nothing about them needs reading until they get there.
 */
export function WaitingBench({
  waiting,
  shortfall,
  titles,
  pickedId,
  onPick,
}: {
  waiting: readonly DockerLeaseRow[];
  shortfall: readonly CapacityShortfall[];
  titles: TicketTitles;
  pickedId: string | undefined;
  onPick: (row: DockerLeaseRow) => void;
}) {
  if (waiting.length === 0) return null;
  const short = describeStillNeeded(shortfall);
  return (
    <ol className="bench" aria-label="Waiting for room, in order">
      {waiting.map((row, index) => {
        const activity = jobActivity(row);
        const subject = jobSubject(row, titles);
        const needs = formatCpus(row.cpus);
        const next = index === 0;
        const wait = row.poll_stalled ? "stopped asking" : describeWait(row);
        return (
          <li key={row.lease_id}>
            <Button
              variant="plain"
              className="bench-job"
              data-testid={`waiting-${row.lease_id}`}
              aria-pressed={row.lease_id === pickedId}
              aria-label={[`${row.position ?? "?"} in line: ${activity}`, subject, `needs ${needs}`, next ? short : null, wait]
                .filter(Boolean)
                .join(", ")}
              title={[activity, subject, `needs ${needs}`, wait].filter(Boolean).join(" · ")}
              onClick={() => onPick(row)}
            >
              <span className="bench-spot">
                <Pot row={row} />
              </span>
              <span className="bench-words">
                <span className="bench-needs">{next ? `Next, needs ${needs}` : needs}</span>
                <span className="bench-activity">{activity}</span>
                {next && subject ? <span className="bench-subject">{subject}</span> : null}
                {row.poll_stalled ? <span className="bench-short">stopped asking</span> : null}
                {next && short && !row.poll_stalled ? <span className="bench-short">{short}</span> : null}
              </span>
            </Button>
          </li>
        );
      })}
    </ol>
  );
}
