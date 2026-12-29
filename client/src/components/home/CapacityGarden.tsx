import { Fragment, type CSSProperties } from "react";

import type { CapacityPoolSummary, DockerLeaseRow } from "../../api/dockerTypes";
import {
  bookedBy,
  formatCpus,
  formatMemory,
  holderStatus,
  holderWarning,
  jobActivity,
  jobSubject,
  liveChildren,
  topLevelHolders,
  type TicketTitles,
} from "../../lib/capacityLease";
import { useElementWidth } from "../../hooks/useElementWidth";
import { plantRows } from "../../lib/gardenCrops";
import { layOutGarden, type PlotRect } from "../../lib/gardenPlots";
import { GardenCrop } from "../garden/GardenCrop";
import { Button } from "../ui/Button";
import "./CapacityGarden.css";

interface PickProps {
  titles: TicketTitles;
  pickedId: string | undefined;
  onPick: (row: DockerLeaseRow) => void;
}

function place({ column, row, columns, rows }: PlotRect): CSSProperties {
  return { gridColumn: `${column} / span ${columns}`, gridRow: `${row} / span ${rows}` };
}

function squaresOf(rect: PlotRect): PlotRect[] {
  return Array.from({ length: rect.columns * rect.rows }, (_, n) => ({
    column: rect.column + (n % rect.columns),
    row: rect.row + Math.floor(n / rect.columns),
    columns: 1,
    rows: 1,
  }));
}

/** Rows of a job's crop over a stretch of its bed. */
function CropRows({ rect, down, seed, wilted }: { rect: PlotRect; down: boolean; seed: string; wilted: boolean }) {
  const perRow = rect.columns * (down ? 3 : 2);
  const rows = down ? rect.rows : rect.rows * 2 - 1;
  return (
    <span className="plot-field" aria-hidden>
      {plantRows(perRow, rows, `${seed}/${rect.column}`).map((spot, index) => (
        <GardenCrop
          key={index}
          seed={seed}
          wilted={wilted}
          style={{ left: `${spot.x}%`, top: `${spot.y}%`, transform: `translate(-50%, -50%) rotate(${spot.turn}deg) scale(${spot.scale})` }}
        />
      ))}
    </span>
  );
}

/** What a job is doing and what for: its ticket's title, else where it works. */
function JobWords({ activity, subject }: { activity: string; subject: string | null }) {
  return (
    <>
      <span className="plot-activity">{activity}</span>
      {subject ? <span className="plot-subject">{subject}</span> : null}
    </>
  );
}

/** The narrowest square its words still fit in, with the path beside it. */
const SQUARE_PX = 88;
const PATH_PX = 5;

/**
 * The machine from above. A job is a planted bed over the squares of cpu it
 * reserved, bare soil is open, and what other programs are using is paved,
 * because nothing can be planted there. Every piece of ground says how much cpu
 * it is and what for, so the picture needs no key.
 */
export function CapacityGarden({
  host,
  holders,
  titles,
  pickedId,
  onPick,
}: PickProps & { host: CapacityPoolSummary; holders: readonly DockerLeaseRow[] }) {
  const [ref, width] = useElementWidth<HTMLDivElement>();
  const jobs = topLevelHolders(holders).map((row) => {
    const children = liveChildren(row, holders);
    const standing = holderStatus(row, children);
    return {
      row,
      activity: jobActivity(row, children),
      subject: jobSubject(row, titles),
      amount: formatCpus(bookedBy(row, children).cpus),
      cpus: bookedBy(row, children).cpus,
      standing,
      warning: holderWarning(row, standing),
    };
  });
  const free = Math.max(0, host.available_after_load.cpus);
  const garden = layOutGarden(jobs, (job) => job.cpus, {
    totalCpus: host.ceiling.cpus,
    freeCpus: free,
    maxColumns: width === null ? 7 : Math.floor((width + PATH_PX) / SQUARE_PX),
  });
  return (
    <div ref={ref}>
      {host.ceiling.cpus > 0 ? (
        <div
          className="plots"
          data-down={garden.down || undefined}
          role="group"
          aria-label={`CPU: jobs ${formatCpus(host.in_use.cpus)}, other programs ${formatCpus(host.external_cpus)}, open ${formatCpus(free)}, of ${formatCpus(host.ceiling.cpus)}`}
          style={{ gridTemplateColumns: `repeat(${garden.columns}, minmax(0, 1fr))` }}
        >
          {/* ux-ok: with no jobs every plot is drawn open, and the panel says so in words. */}
          {garden.beds.map(({ item: { row, activity, subject, amount, standing, warning }, rects: [main, ...rest] }) => (
            <Fragment key={row.lease_id}>
              <Button
                variant="plain"
                className="plot-bed"
                data-testid={`bed-${row.lease_id}`}
                data-large={main.rows > 1 || undefined}
                style={place(main)}
                aria-pressed={row.lease_id === pickedId}
                aria-label={[activity, subject, amount, warning ?? standing].filter(Boolean).join(", ")}
                title={[amount, activity, subject].filter(Boolean).join(" · ")}
                onClick={() => onPick(row)}
              >
                {main.rows > 1 ? (
                  <CropRows rect={main} down={garden.down} seed={row.lease_id} wilted={warning !== null} />
                ) : null}
                <span className="plot-words">
                  <span className="plot-top">
                    <b>{amount}</b>
                    {main.rows > 1 ? null : <GardenCrop seed={row.lease_id} wilted={warning !== null} />}
                  </span>
                  <JobWords activity={activity} subject={subject} />
                </span>
              </Button>
              {rest.map((rect) => (
                <span
                  key={`${rect.column}:${rect.row}`}
                  className="plot-bed"
                  data-picked={row.lease_id === pickedId || undefined}
                  style={place(rect)}
                  aria-hidden
                >
                  <CropRows rect={rect} down={garden.down} seed={row.lease_id} wilted={warning !== null} />
                </span>
              ))}
            </Fragment>
          ))}
          {garden.paved.map((rect, index) => (
            <span key={`${rect.column}:${rect.row}`} className="plot-paved" style={place(rect)}>
              {index === 0 && host.external_cpus > 0 ? (
                <span className="plot-sign">
                  <b>{formatCpus(host.external_cpus)}</b> other programs
                </span>
              ) : null}
            </span>
          ))}
          {garden.open.flatMap(squaresOf).map((square) => (
            <span key={`${square.column}:${square.row}`} className="plot-open" style={place(square)} />
          ))}
          {garden.open.slice(0, 1).map((rect) => (
            <span key="open" className="plot-open-sign" style={place(rect)}>
              <span className="plot-sign">
                <b>{formatCpus(free)}</b> open
              </span>
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** Memory is what the garden is watered with: a channel along it, filled as far as it is reserved. */
export function MemoryBar({ host }: { host: CapacityPoolSummary }) {
  const used = host.in_use.memory_mb;
  const total = host.ceiling.memory_mb;
  const text = `${formatMemory(used)} of ${formatMemory(total)} reserved`;
  return (
    <div className="plots-memory">
      <span>Memory</span>
      <span
        className="plots-memory-bar"
        role="meter"
        aria-label="Memory"
        aria-valuemin={0}
        aria-valuemax={Math.max(total, used)}
        aria-valuenow={used}
        aria-valuetext={text}
      >
        <span style={{ width: `${total > 0 ? Math.min(100, (used / total) * 100) : 0}%` }} />
      </span>
      <span aria-hidden>
        {formatMemory(used)} of {formatMemory(total)}
      </span>
    </div>
  );
}
