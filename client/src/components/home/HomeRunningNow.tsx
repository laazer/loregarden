import type { CSSProperties } from "react";
import { Link } from "react-router-dom";

import type { TicketSummary } from "../../api/types";
import { duration } from "../../lib/duration";
import type { ActiveRun } from "../../lib/queueSocket";
import { runQuiet } from "../../lib/runningTickets";
import { willRerunStageKeys } from "../../lib/stageDisplay";
import { Button } from "../ui/Button";
import { VineRow } from "../vine/VineRow";
import { NothingYet } from "../garden/GardenState";
import "./HomeRunningNow.css";

/**
 * Home's second question: what is moving right now, how far along is it, and
 * is it still moving?
 *
 * A card per ticket holding a lane (the lane count caps them), with its stages
 * as a vine across it: leaves done, a bud on the one running with its name
 * under it, bare cane to go, so "6 of 13" is a distance. Each card carries the
 * run's latest line and how long it has been quiet; past ten minutes that turns
 * amber and the vine fades, so a hung run stands out from a busy one. The card
 * opens the ticket. The stages come from the ticket list Home already reads, so
 * another workspace's run shows its count without a vine.
 */
export function HomeRunningNow({
  runs,
  ticketsById,
  lanes,
  error,
  onOpenTicket,
}: {
  runs: readonly ActiveRun[];
  ticketsById: ReadonlyMap<string, TicketSummary>;
  /** Busy and total lanes, or null before the queue's first snapshot. */
  lanes: { busy: number; max: number } | null;
  error: string | null;
  onOpenTicket: (ticketId: string) => void;
}) {
  return (
    <section className="home-section" aria-labelledby="home-running-now">
      <div className="home-section-head">
        <h2 id="home-running-now">Running now</h2>
        <span className="home-section-count">
          {lanes ? `${lanes.busy} of ${lanes.max} lanes` : "…"}
        </span>
        <Link className="home-section-link" to="/machine/lanes">
          Lanes →
        </Link>
      </div>
      {error ? (
        <p className="home-empty home-empty--error" role="status">
          Couldn&apos;t reach the queue: {error}. Retrying.
        </p>
      ) : runs.length === 0 && lanes ? (
        <NothingYet
          line
          title={`Nothing is running; ${lanes.max - lanes.busy} lanes are free`}
          action={
            <Link className="btn-secondary btn-compact" to="/machine/lanes">
              Start a ticket
            </Link>
          }
        />
      ) : (
        <ul className="home-runs">
          {runs.map((run) => (
            <RunCard key={run.ticket_id} run={run} ticket={ticketsById.get(run.ticket_id)} onOpenTicket={onOpenTicket} />
          ))}
        </ul>
      )}
    </section>
  );
}

function RunCard({
  run,
  ticket,
  onOpenTicket,
}: {
  run: ActiveRun;
  ticket: TicketSummary | undefined;
  onOpenTicket: (ticketId: string) => void;
}) {
  const stages = ticket?.stages ?? [];
  const at = stages.findIndex((stage) => stage.status === "running");
  const done = stages.length ? stages.filter((stage) => stage.status === "done").length : run.stages_done;
  const total = stages.length || run.stages_total;
  const rerun = willRerunStageKeys(stages);
  const quiet = runQuiet(run);
  const name = run.ticket_title || ticket?.title || run.ticket_code || "A ticket";
  const along = { "--along": at < 0 ? 0 : (at + 1) / stages.length } as CSSProperties;
  return (
    <li>
      <Button variant="plain" className="home-run" onClick={() => onOpenTicket(run.ticket_id)}>
        <span className="home-run-line">
          <span className="home-run-title" title={name}>
            {name}
          </span>
          <span className="home-run-time">{duration(run.elapsed_seconds)}</span>
        </span>
        <span className="home-run-line">
          <span className="home-run-activity" title={run.activity_text || undefined}>
            {run.activity_text || "Has not written anything yet"}
          </span>
          {quiet ? (
            <span className="home-run-quiet" data-flagged={quiet.flagged || undefined}>
              {quiet.label}
            </span>
          ) : null}
        </span>
        {stages.length ? <VineRow stages={stages} rerun={rerun} quiet={quiet?.flagged ?? false} /> : null}
        <span className="home-run-stage" data-flagged={quiet?.flagged || undefined} style={along}>
          <span>{stages[at]?.name || (run.status === "running" ? "Running" : run.status)}</span>
        </span>
        <span className="home-run-line home-run-meta">
          <span>{ticket?.external_id || run.ticket_code}</span>
          {total ? (
            <span>
              {done ?? 0} of {total} stages done{rerun.size ? `, ${rerun.size} to rerun` : ""}
            </span>
          ) : null}
        </span>
      </Button>
    </li>
  );
}
