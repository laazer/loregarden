import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import type { DockerLeaseRow } from "../../api/dockerTypes";
import { ticketPath } from "../../lib/appNavigation";
import {
  describeChildCost,
  describeWait,
  formatCpus,
  formatDuration,
  formatMemory,
  holderStatus,
  holderWarning,
  jobActivity,
  jobPlace,
  overtimeNote,
} from "../../lib/capacityLease";
import { Button } from "../ui/Button";

interface LeaseRowProps {
  row: DockerLeaseRow;
  pendingId: string | null;
  onEnd: (row: DockerLeaseRow) => void;
}

/** What is running; opens its ticket when the lease names one. */
function LeaseName({ row, name }: { row: DockerLeaseRow; name: string }) {
  const where = jobPlace(row);
  return (
    <span className="home-lease-name" title={row.holder_label}>
      {row.ticket_id ? (
        <Link to={ticketPath(row.ticket_id, row.agent_run_id ? "timeline" : "diff")}>{name}</Link>
      ) : (
        name
      )}
      {where ? <span className="home-lease-where"> {where}</span> : null}
    </span>
  );
}

/** A lease ends through the same confirm as on the Machine page. */
function EndLease({ row, pending, onEnd }: { row: DockerLeaseRow; pending: boolean; onEnd: LeaseRowProps["onEnd"] }) {
  const waiting = row.status === "waiting";
  // The branch makes the name unique: a line of seven is mostly the same suite.
  const place = jobPlace(row);
  const what = place ? `${jobActivity(row)} on ${place}` : jobActivity(row);
  return (
    <Button
      variant="secondary"
      compact
      disabled={pending}
      aria-label={`${waiting ? "Drop from line" : "Release"}: ${what}`}
      onClick={() => onEnd(row)}
    >
      {pending ? "Ending…" : waiting ? "Drop" : "Release"}
    </Button>
  );
}

function Warning({ children }: { children: ReactNode }) {
  return <span className="home-lease-warning">{children}</span>;
}

function cost(row: DockerLeaseRow): string {
  return `${formatCpus(row.cpus)} · ${formatMemory(row.memory_mb)}`;
}

export function HomeHolderRow({
  row,
  childLeases,
  pendingId,
  onEnd,
}: LeaseRowProps & { childLeases: readonly DockerLeaseRow[] }) {
  const status = holderStatus(row, childLeases);
  const warning = holderWarning(row, status);
  const overtime = overtimeNote(row, childLeases);
  const held = row.held_seconds === null ? "" : ` ${formatDuration(row.held_seconds)}`;
  const pending = pendingId === row.lease_id;
  return (
    <li className="home-lease" data-testid={`home-lease-${row.lease_id}`}>
      <div className="home-lease-copy">
        <LeaseName row={row} name={jobActivity(row, childLeases)} />
        <span className="home-lease-meta">
          {cost(row)} reserved · {status === "reserved, idle" ? "idle" : "running"}
          {held}
          {row.progress ? ` · ${row.progress.summary}` : ""}
        </span>
        {warning ? <Warning>{warning}</Warning> : null}
        {overtime ? <Warning>{overtime}</Warning> : null}
        {row.priority_reason ? <span className="home-lease-meta">Prioritized: {row.priority_reason}</span> : null}
      </div>
      <EndLease row={row} pending={pending} onEnd={onEnd} />
      {childLeases.length > 0 ? (
        <ul className="home-lease-children">
          {childLeases.map((child) => (
            <li key={child.lease_id} className="home-lease" data-testid={`home-lease-${child.lease_id}`}>
              <div className="home-lease-copy">
                <span className="home-lease-name" title={child.holder_label}>
                  {jobActivity(child)}
                </span>
                <span className="home-lease-meta">{describeChildCost(child)}</span>
              </div>
              {/* Releasing the parent ends its children, so theirs is held too. */}
              <EndLease row={child} pending={pending || pendingId === child.lease_id} onEnd={onEnd} />
            </li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

export function HomeWaiterRow({ row, pendingId, onEnd }: LeaseRowProps) {
  return (
    <li className="home-lease home-lease--waiting" data-testid={`home-lease-${row.lease_id}`}>
      <span className="home-lease-position">{row.position ?? "?"}</span>
      <div className="home-lease-copy">
        <LeaseName row={row} name={jobActivity(row)} />
        <span className="home-lease-meta">
          {cost(row)} · {describeWait(row)}
        </span>
        {row.poll_stalled ? (
          <Warning>
            no poll for {formatDuration(row.last_seen_seconds_ago ?? 0)}
            {row.drops_in_seconds !== null ? `, dropped in ${formatDuration(row.drops_in_seconds)} unless it polls` : ""}
          </Warning>
        ) : null}
        {row.priority_reason ? <span className="home-lease-meta">Prioritized: {row.priority_reason}</span> : null}
      </div>
      <EndLease row={row} pending={pendingId === row.lease_id} onEnd={onEnd} />
    </li>
  );
}
