import { useState } from "react";

import type { ArtifactTab } from "../../lib/appNavigation";
import type { NeedsYouRow } from "../../lib/homeNeedsYou";
import { Button } from "../ui/Button";
import { StatusChip } from "../ui/StatusChip";
import { AllClear, LoadFailed } from "../garden/GardenState";

type Kind = NeedsYouRow["kind"];

/** The four kinds in the order to take them, and what one or many are called. */
const KINDS: readonly { kind: Kind; one: string; many: string }[] = [
  { kind: "approval", one: "approval", many: "approvals" },
  { kind: "ship", one: "ship", many: "ships" },
  { kind: "failed", one: "failed", many: "failed" },
  { kind: "person", one: "ticket", many: "tickets" },
];

/** A ship row is one PR to fix, however many done tickets it carries. */
function countOf(rows: readonly NeedsYouRow[], kind: Kind): number {
  return rows.reduce(
    (n, row) => n + (row.kind !== kind ? 0 : row.kind === "approval" || row.kind === "failed" ? row.count : 1),
    0,
  );
}

/** Past this a sprig is full; its number carries the rest. */
const SPRIG_LEAVES = 14;

/** A sprig with a leaf per thing waiting, so the biggest pile is the longest. */
function Sprig({ count }: { count: number }) {
  const leaves = Math.min(count, SPRIG_LEAVES);
  const width = 10 + Math.ceil(leaves / 2) * 9;
  return (
    <svg className="home-sprig-leaves" viewBox={`0 0 ${width} 24`} width={width * 1.25} height="30" aria-hidden focusable="false">
      <path className="home-sprig-stem" d={`M1 13 Q ${width / 2} 10, ${width - 5} 12`} />
      {Array.from({ length: leaves }, (_, index) => {
        const x = 3 + Math.floor(index / 2) * 9;
        const up = index % 2 === 0;
        return (
          <path
            key={index}
            className="home-sprig-leaf"
            transform={`translate(${x} 12) scale(1 ${up ? 1 : -1})`}
            d="M0 0 C 0 -6, 4 -10, 10 -10.5 C 10 -4.5, 6 -0.5, 0 0 Z"
          />
        );
      })}
    </svg>
  );
}

/**
 * Home's first question: what is waiting on me, and where do I start?
 *
 * One row per thing to do, and the row is the action: an approval group opens
 * the inbox (on its ticket when the group has one), a failed run or a ticket
 * waiting on a person opens the ticket. The sprigs above say how the pile is
 * made up, a leaf per thing, and picking one lists only its kind. Every row is
 * listed, biggest piles first, and the list scrolls inside its panel.
 */
export function HomeNeedsYou({
  rows,
  loading,
  failures,
  error,
  status = [],
  onOpenApproval,
  onOpenTicket,
  onOpenInbox,
}: {
  rows: readonly NeedsYouRow[];
  loading: boolean;
  /** Sources whose read failed, each with its own way to try again. */
  failures: readonly { what: string; error: unknown; onRetry: () => Promise<unknown> }[];
  /** Why a source could not be asked, already in words; one line each. */
  error: string[];
  /** Incomplete-but-usable notes (not the unavailable error path). */
  status?: string[];
  onOpenApproval: (ticketId: string | null) => void;
  onOpenTicket: (ticketId: string, tab?: ArtifactTab) => void;
  onOpenInbox: () => void;
}) {
  const [picked, setPicked] = useState<Kind | null>(null);
  const kinds = KINDS.map((entry) => ({ ...entry, count: countOf(rows, entry.kind) })).filter((entry) => entry.count > 0);
  // A kind that has emptied out must not leave its filter hiding the rest.
  const only = kinds.some((entry) => entry.kind === picked) ? picked : null;
  const shown = only ? rows.filter((row) => row.kind === only) : rows;
  return (
    <section className="home-section" aria-labelledby="home-needs-you">
      <div className="home-section-head">
        <h2 id="home-needs-you">Needs you</h2>
        <span className="home-section-count">{loading ? "…" : ""}</span>
        <Button variant="plain" className="home-section-link" onClick={onOpenInbox}>
          Open inbox →
        </Button>
      </div>
      {kinds.length > 0 ? (
        <div className="home-sprigs" role="group" aria-label="Show only">
          {kinds.map(({ kind, one, many, count }) => (
            <Button
              key={kind}
              variant="plain"
              className="home-sprig"
              data-kind={kind}
              aria-pressed={only === kind}
              onClick={() => setPicked(only === kind ? null : kind)}
            >
              <Sprig count={count} />
              <span>{`${count} ${count === 1 ? one : many}`}</span>
            </Button>
          ))}
        </div>
      ) : null}
      {failures.map((failure) => (
        <LoadFailed key={failure.what} line {...failure} />
      ))}
      {error.map((line, index) => (
        // The lines are one per source, in a fixed order, so the index is the
        // stable identity; two sources that fail the same way share a message.
        <p key={`error-${index}`} className="home-empty home-empty--error" role="status">
          {line}
        </p>
      ))}
      {status.map((line, index) => (
        <p key={`status-${index}`} className="home-empty" role="status" aria-label={line}>
          {line}
        </p>
      ))}
      {!loading && rows.length === 0 && failures.length === 0 && error.length === 0 && status.length === 0 ? (
        <AllClear line title="Nothing needs you" />
      ) : null}
      {rows.length > 0 ? (
        <ul className="home-rows">
          {shown.map((row) => (
            <li key={row.key}>
              <Button
                variant="plain"
                className="home-needs-row"
                onClick={() =>
                  row.kind === "approval"
                    ? onOpenApproval(row.ticketId)
                    : onOpenTicket(row.ticketId, row.kind === "ship" ? "pr" : undefined)
                }
              >
                <StatusChip {...row.chip} />
                <span className="home-needs-title">
                  {row.title}
                  {(row.kind === "approval" || row.kind === "failed") && row.count > 1 ? (
                    <span className="home-needs-count">×{row.count}</span>
                  ) : null}
                </span>
                <span className="home-needs-where" title={row.where}>
                  {row.where}
                </span>
                <span className="home-needs-act" aria-hidden="true">
                  {row.kind === "approval"
                    ? row.count > 1
                      ? `Review ${row.count}`
                      : "Review"
                    : "Open"}
                </span>
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
