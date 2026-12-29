import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../../api/client";
import type { TicketDetail } from "../../api/client";
import type { CapacityWait, LedgerAttempt, TicketArtifactItem, TicketTreeNode, TransientRetryNotice } from "../../api/types";
import { machinePath } from "../../lib/appNavigation";
import { duration } from "../../lib/duration";
import { ACTIVE_LEDGER_STATUSES } from "../../lib/ledgerStatus";
import { attemptRows, ticketFailure, type AttemptRow as AttemptRowModel } from "../../lib/ticketFailure";
import { buildTicketTimeline, isErrorOutput, isFailedStatus, type TimelineVisit } from "../../lib/ticketTimeline";
import { weaveHistory } from "../../lib/ticketTimelineHistory";
import { formatLocalTimestamp } from "../../lib/timestamps";
import type { HistoryLine } from "../../utils/ticketHistory";
import { navigateToTicketTab } from "../../lib/useAppNavigation";
import { describeError } from "../../state/toastStore";
import { LaneLogView } from "../logs/LaneLogView";
import { StageFanoutPanel } from "../StageFanoutPanel";
import { ChildStageBoard } from "./ChildStageBoard";
import { BetweenVisits, useTicketHistoryLines, VisitHistory } from "./TimelineHistory";
import { Button } from "../ui/Button";
import { DocumentFreshnessChip } from "../ui/DocumentFreshnessChip";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { formatShortTime, openOutput, outputTitle } from "../../lib/ticketOutputs";
import { KindTag, VerdictPill } from "./outputParts";
import "./ArtifactPane.css";

const STDERR_PREVIEW_LINES = 8;

/**
 * Below this a wait is not worth a line. Measured, not chosen: one of
 * lg-reference-sources-1912's five gate leases was granted in 0.1s, and "waited
 * 0s for machine capacity" says nothing a reader can use. The server already
 * applies the same floor per visit; the ticket's total has to be judged here,
 * because `total_seconds` can legitimately be 0.1 with `capacity_wait` present.
 */
const CAPACITY_WAIT_FLOOR_SECONDS = 5;

/**
 * How much of this ticket's wall-clock was queueing rather than working.
 *
 * On lg-reference-sources-1912, 29 of 57 minutes was spent waiting for machine
 * capacity against 8 minutes of agent work — and until this clause existed the
 * summary stated only the 8, so nobody could make the comparison. The figure is
 * also the action: a Link to Machine → Capacity, where the holders of the line
 * are, because a wait a reader cannot act on ends at the text.
 *
 * Absent is not zero. A null (or missing) `capacity_wait` means the ledger is
 * switched off or this ticket predates it, so the clause is omitted entirely
 * rather than rendered as a measurement nobody made.
 *
 * The link names where it goes rather than ending at the figure, so a reader
 * on a keyboard hears the destination and not just the number.
 */
function CapacityWaitClause({ wait }: { wait: CapacityWait | null | undefined }) {
  if (!wait) return null;
  if (wait.total_seconds < CAPACITY_WAIT_FLOOR_SECONDS) {
    return <span className="tl-summary-wait">· no capacity wait</span>;
  }
  return (
    <Link className="tl-summary-wait" to={machinePath("capacity")}>
      · {duration(wait.total_seconds)} waiting for machine capacity — open the capacity
      board
    </Link>
  );
}

/**
 * The wait a stage visit sat through before it started, as one quiet line under
 * the stage name. A re-acquire is worded differently because it is a different
 * event: the parent lease was given back for a park a person had to resolve,
 * and this ticket paid the line a second time. That cost is legible nowhere else.
 *
 * Null (or missing) means the visit's attributed waits were under the server's
 * 5-second floor, so there is no line — not a line saying zero.
 */
function VisitWait({ seconds, afterPark }: { seconds: number | null | undefined; afterPark: boolean }) {
  if (seconds === null || seconds === undefined) return null;
  return (
    <div className="tl-visit-wait">
      {afterPark
        ? `re-acquired after ${duration(seconds)}`
        : `waited ${duration(seconds)} for machine capacity`}
    </div>
  );
}

/**
 * "What happened to this ticket, and where is it now?"
 *
 * One list of stage visits, most recent first, each holding its attempts and the
 * outputs that landed while it ran. It replaces four views that each held a
 * slice of the same story — Logs, Context, Ledger and Errors — so an error is
 * read next to the stage it happened in, and a revisit shows up as a second
 * visit rather than as one more row in a flat list.
 *
 * What stopped the ticket leads the page above this tab (`TicketFailurePanel`);
 * here the attempt it came from says so, and the failures before it fold into
 * one row. Automatic retries and approvals waiting come first, and only when
 * there are some.
 */
/**
 * A ticket's run ledger and what each stage produced, as one timeline. Polled
 * every two seconds while a run is live. The Timeline tab and the ticket's
 * chat thread read the same queries, so the two never disagree.
 */
export function useTicketTimeline(ticketId: string, isActive: boolean) {
  const ledger = useQuery({
    queryKey: ["ticket-ledger", ticketId],
    queryFn: () => api.ticketLedger(ticketId),
    refetchInterval: isActive ? 2000 : false,
  });
  // Same key as the Dashboard's feed query, so this reuses that fetch.
  const feed = useQuery({
    queryKey: ["ticket-artifacts", ticketId],
    queryFn: () => api.ticketArtifacts(ticketId),
    refetchInterval: isActive ? 2000 : false,
  });
  const timeline = useMemo(
    () => buildTicketTimeline(ledger.data?.visits ?? [], feed.data?.items ?? []),
    [ledger.data?.visits, feed.data?.items],
  );
  return { ledger, feed, timeline };
}

export function TicketTimeline({
  ticket,
  isActive,
  pendingApprovals,
  childTickets,
  onOpenRunLog,
  onOpenTicket,
}: {
  ticket: TicketDetail;
  isActive: boolean;
  pendingApprovals: number;
  /** The tickets directly under this one, from the board's tree. */
  childTickets: readonly TicketTreeNode[];
  onOpenRunLog: (runId: string) => void;
  onOpenTicket: (ticketId: string) => void;
}) {
  const { ledger, feed, timeline } = useTicketTimeline(ticket.id, isActive);
  const { history, lines } = useTicketHistoryLines(ticket.id, isActive);
  const entries = useMemo(() => weaveHistory(timeline.visits, lines), [timeline.visits, lines]);

  // The stages come from the ledger alone; the feed only hangs outputs on them.
  // The feed is the heavier read, so a done ticket's stages are not held behind
  // it — except before any run, where the feed's outputs are all there is.
  const noVisits = (ledger.data?.visits.length ?? 0) === 0;
  if (ledger.isPending || (noVisits && feed.isPending)) {
    return <PaneSkeleton variant="list" rows={6} label="Loading timeline…" />;
  }
  if (ledger.isError) {
    return (
      <div className="ap-state" role="alert">
        <div className="ap-state-title">Could not load this ticket&rsquo;s run ledger</div>
        <div className="ap-state-body">{describeError(ledger.error, "The request failed.")}</div>
        <Button variant="secondary" compact onClick={() => void ledger.refetch()}>
          Try again
        </Button>
      </div>
    );
  }

  const stageNames = new Map(ticket.stages.map((stage) => [stage.key, stage.name]));
  const nothingYet = timeline.visits.length === 0 && timeline.beforeFirstRun.length === 0;
  // A parent that never ran a stage itself: its story is the tickets under it.
  const onlyChildren = timeline.visits.length === 0 && ticket.child_count > 0;
  const newestFirst = [...timeline.visits].reverse();
  const current = newestFirst.find((visit) => visit.active);
  // The attempt whose output the failure panel above already shows.
  const shownAbove = ticketFailure(ticket, timeline.visits)?.attempt?.run_id ?? null;
  const data = ledger.data;

  return (
    <div className="tl">
      <Attention ticket={ticket} pendingApprovals={pendingApprovals} />

      {feed.isError ? (
        <div className="tl-feed-note" role="alert">
          <span>
            Could not load what each stage produced: {describeError(feed.error, "The request failed.")}
          </span>
          <Button variant="secondary" compact onClick={() => void feed.refetch()} disabled={feed.isFetching}>
            Try again
          </Button>
        </div>
      ) : feed.isPending ? (
        <div className="tl-feed-note" role="status">
          Loading what each stage produced…
        </div>
      ) : null}

      {history.isError ? (
        <div className="tl-feed-note" role="alert">
          <span>
            Could not load this ticket&rsquo;s history: {describeError(history.error, "The request failed.")}
          </span>
          <Button variant="secondary" compact onClick={() => void history.refetch()} disabled={history.isFetching}>
            Try again
          </Button>
        </div>
      ) : null}

      {onlyChildren ? (
        <>
          <ChildStageBoard
            parentId={ticket.id}
            parentStages={ticket.stages}
            childNodes={childTickets}
            onOpenTicket={onOpenTicket}
            onOpenRunLog={onOpenRunLog}
          />
          {timeline.beforeFirstRun.length > 0 || lines.length > 0 ? (
            <ol className="tl-list">
              <BetweenOnly entries={entries} />
              <BeforeFirstRun outputs={timeline.beforeFirstRun} ticketId={ticket.id} />
            </ol>
          ) : null}
        </>
      ) : nothingYet ? (
        <>
          <div className="ap-state">
            <div className="ap-state-title">Nothing has run for this ticket yet</div>
            <div className="ap-state-body">
              Start a run from the workflow pane. Each stage appears here as it runs, with what it produced.
            </div>
          </div>
          {lines.length > 0 ? (
            <ol className="tl-list">
              <BetweenOnly entries={entries} />
            </ol>
          ) : null}
        </>
      ) : (
        <>
          {ticket.child_count > 0 ? (
            // A ticket that ran stages and then got children (a split) shows
            // where the children are first; its own stages follow.
            <>
              <ChildStageBoard
                parentId={ticket.id}
                parentStages={ticket.stages}
                childNodes={childTickets}
                onOpenTicket={onOpenTicket}
                onOpenRunLog={onOpenRunLog}
              />
              <h3 className="tl-own-heading">This ticket&rsquo;s own stages</h3>
            </>
          ) : null}
          <div className="tl-summary">
            {current ? (
              <span className="tl-summary-now">
                Now: {stageNames.get(current.visit.stage_key) ?? current.visit.stage_key}
              </span>
            ) : null}
            <span>
              {data.total_runs} run{data.total_runs === 1 ? "" : "s"}
              {data.total_seconds > 0 ? ` · ${duration(data.total_seconds)} of agent time` : ""}
            </span>
            <CapacityWaitClause wait={data.capacity_wait} />
            {data.reworked_stages.length > 0 ? (
              <span className="tl-summary-warn">Went back to: {data.reworked_stages.join(", ")}</span>
            ) : null}
          </div>

          {/* The stage visits with the history woven in: what the control
              plane decided about a stage inside its visit, what happened to
              the ticket between visits where it happened. */}
          <ol className="tl-list">
            {entries.map((entry) =>
              entry.kind === "visit" ? (
                <VisitItem
                  key={entry.visit.key}
                  visit={entry.visit}
                  stageName={stageNames.get(entry.visit.visit.stage_key) ?? entry.visit.visit.stage_key}
                  ticketId={ticket.id}
                  isLatest={entry.visit === newestFirst[0]}
                  shownAbove={shownAbove}
                  onOpenRunLog={onOpenRunLog}
                  history={entry.lines}
                />
              ) : (
                <BetweenVisits key={entry.key} lines={entry.lines} />
              ),
            )}
            <BeforeFirstRun outputs={timeline.beforeFirstRun} ticketId={ticket.id} />
          </ol>

        </>
      )}

      {ticket.stages.length > 0 ? (
        <details className="tl-fanout">
          <summary>Run one stage several ways</summary>
          <StageFanoutPanel
            ticketId={ticket.id}
            stages={ticket.stages.map((stage) => ({ key: stage.key, name: stage.name }))}
          />
        </details>
      ) : null}
    </div>
  );
}

/** The history of a ticket with no stage visits of its own: every line falls between. */
function BetweenOnly({ entries }: { entries: ReturnType<typeof weaveHistory> }) {
  return (
    <>
      {entries.map((entry) => (entry.kind === "between" ? <BetweenVisits key={entry.key} lines={entry.lines} /> : null))}
    </>
  );
}

/** Outputs attached before any stage ran: an import's context, an integration diff. */
function BeforeFirstRun({
  outputs,
  ticketId,
}: {
  outputs: readonly TicketArtifactItem[];
  ticketId: string;
}) {
  if (outputs.length === 0) return null;
  return (
    <li className="tl-visit tl-visit--quiet">
      <div className="tl-visit-static">
        <span className="tl-dot" aria-hidden />
        <span className="tl-stage">Before the first run</span>
        <span className="tl-meta">
          {outputs.length} output{outputs.length === 1 ? "" : "s"}
        </span>
      </div>
      <OutputList outputs={outputs} ticketId={ticketId} />
    </li>
  );
}

// An error output on a stage that succeeded is a warning about the stage, not a
// failure of it: on lg-initiatives-cross-755 every stage carried the same
// "handoff not validated" row, and painting them all as failed hid the one
// signal that matters — a run that actually failed.
//
// The colour is where the stage stands now: a stage whose latest run succeeded
// is green even after failed attempts or a second pass. The "N failed" and
// "2nd pass" tags keep that history on the row.
function visitTone(visit: TimelineVisit): string {
  if (visit.active) return "active";
  if (visit.latestRunSucceeded) return "good";
  if (isFailedStatus(visit.visit.status) || visit.failedAttempts.length > 0) return "bad";
  if (visit.visit.visit_number > 1 || visit.errorCount > 0) return "warn";
  return "good";
}

function attemptsLabel(visit: TimelineVisit): string {
  const count = visit.visit.attempts.length;
  if (visit.visit.is_parallel) return `${count} lanes`;
  return count > 1 ? `${count} attempts` : "";
}

function ordinal(n: number): string {
  const suffix = n % 10 === 2 && n % 100 !== 12 ? "nd" : n % 10 === 3 && n % 100 !== 13 ? "rd" : "th";
  return `${n}${suffix} pass`;
}

/**
 * One stage visit: its head line, and on opening its attempts and outputs.
 * The Timeline tab lists them; a ticket's chat thread places each where it
 * ended (`lib/ticketChatSteps.ts`).
 */
export function VisitItem({
  visit,
  stageName,
  ticketId,
  isLatest,
  shownAbove,
  onOpenRunLog,
  openFailed = true,
  history = [],
}: {
  visit: TimelineVisit;
  stageName: string;
  ticketId: string;
  isLatest: boolean;
  shownAbove: string | null;
  onOpenRunLog: (runId: string) => void;
  /**
   * Whether a failed visit opens on its own. The tab opens every failure; a
   * thread opens only the newest step and the live one, or a long history of
   * failed passes would bury the conversation.
   */
  openFailed?: boolean;
  /** What the control plane decided about this visit: gates, holds, repairs. */
  history?: readonly HistoryLine[];
}) {
  const bodyId = useId();
  const tone = visitTone(visit);
  // Open by default where there is something to act on: what is running now,
  // what failed, and the most recent stage. Everything else is history.
  const [toggled, setToggled] = useState<boolean | null>(null);
  const open = toggled ?? (isLatest || visit.active || (openFailed && tone === "bad"));
  const failedRuns = visit.failedAttempts.length;
  const extra = attemptsLabel(visit);
  // One live log per stage: a five-lane fan-out tailing five logs at once is
  // five polls and a wall of interleaved output. The other lanes keep "Log".
  const liveRunId = visit.visit.attempts.find((attempt) => ACTIVE_LEDGER_STATUSES.has(attempt.status))?.run_id;

  return (
    <li className={`tl-visit tl-visit--${tone}`}>
      <Button
        variant="plain"
        className="tl-visit-head"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setToggled(!open)}
      >
        <span className="tl-dot" aria-hidden />
        <span className="tl-stage">{stageName}</span>
        {visit.visit.visit_number > 1 ? <span className="tl-tag tl-tag--warn">{ordinal(visit.visit.visit_number)}</span> : null}
        {extra ? <span className="tl-meta">{extra}</span> : null}
        {failedRuns > 0 ? <span className="tl-tag tl-tag--bad">{failedRuns} failed</span> : null}
        {visit.errorCount > 0 ? (
          <span className="tl-tag tl-tag--warn">
            {visit.errorCount} error{visit.errorCount === 1 ? "" : "s"}
          </span>
        ) : null}
        {visit.outputs.length > 0 ? (
          <span className="tl-meta">
            {visit.outputs.length} output{visit.outputs.length === 1 ? "" : "s"}
          </span>
        ) : null}
        <span className="tl-head-end">
          <span className="tl-when">
            {visit.active ? (
              <span className="tl-live">{visit.visit.status.replace("_", " ")}</span>
            ) : (
              <span>{duration(visit.durationSeconds)}</span>
            )}
            {visit.startedAt ? (
              <>
                {" · "}
                <span title={formatLocalTimestamp(visit.startedAt.toISOString())}>
                  {formatShortTime(visit.startedAt.toISOString())}
                </span>
              </>
            ) : null}
          </span>
          <span className="tl-chevron" aria-hidden>
            {open ? "▾" : "▸"}
          </span>
        </span>
      </Button>

      <VisitWait
        seconds={visit.visit.capacity_wait_seconds}
        afterPark={visit.visit.capacity_wait_after_park ?? false}
      />

      {open ? (
        <div id={bodyId} className="tl-visit-body">
          <ul className="tl-attempts">
            {attemptRows(visit.visit.attempts, { isParallel: visit.visit.is_parallel, standAlone: shownAbove }).map((row) =>
              row.kind === "attempt" ? (
                <AttemptRow
                  key={row.attempt.run_id}
                  attempt={row.attempt}
                  note={row.attempt.run_id === shownAbove ? "output shown above" : ""}
                  showExcerpt={row.attempt.run_id !== shownAbove}
                  showLiveLog={row.attempt.run_id === liveRunId}
                  onOpenRunLog={onOpenRunLog}
                />
              ) : (
                <FailedRunRow key={row.attempts[0].run_id} row={row} onOpenRunLog={onOpenRunLog} />
              ),
            )}
          </ul>
          <VisitHistory lines={history} />
          {visit.outputs.length > 0 ? (
            <OutputList outputs={visit.outputs} ticketId={ticketId} stageName={stageName} />
          ) : (
            <div className="tl-none">No outputs recorded while this stage ran.</div>
          )}
        </div>
      ) : null}
    </li>
  );
}

function AttemptRow({
  attempt,
  note,
  showExcerpt,
  showLiveLog,
  onOpenRunLog,
}: {
  attempt: LedgerAttempt;
  /** Said after the agent: "output shown above" when the failure panel holds it. */
  note: string;
  /** Off where the output is already on screen: in the panel, or once for a run of the same error. */
  showExcerpt: boolean;
  showLiveLog: boolean;
  onOpenRunLog: (runId: string) => void;
}) {
  const running = ACTIVE_LEDGER_STATUSES.has(attempt.status);
  const failed = isFailedStatus(attempt.status);
  const excerpt =
    failed && showExcerpt ? attempt.error_tail.split("\n").slice(-STDERR_PREVIEW_LINES).join("\n") : "";
  return (
    <li>
      <div className="tl-attempt-row">
        <span className="tl-agent">
          {attempt.agent_id}
          {attempt.skill_name ? <span className="tl-skill"> · {attempt.skill_name}</span> : null}
          {note ? <span className="tl-skill"> · {note}</span> : null}
        </span>
        <span className={`tl-status${running ? " tl-status--active" : failed ? " tl-status--bad" : ""}`}>
          {attempt.status.replace("_", " ")}
        </span>
        <span className="tl-attempt-time" title={formatLocalTimestamp(attempt.started_at)}>
          {attempt.duration_seconds !== null ? duration(attempt.duration_seconds) : ""}
        </span>
        <Button
          variant="plain"
          className="tl-link"
          onClick={() => onOpenRunLog(attempt.run_id)}
          aria-label={`Open the log of ${attempt.agent_id} run ${attempt.run_code}`}
        >
          Log
        </Button>
      </div>
      {excerpt ? (
        <pre
          className="tl-stderr scroll-focus-ring"
          role="group"
          aria-label="Attempt error output"
          tabIndex={0}
        >
          {excerpt}
        </pre>
      ) : null}
      {running && showLiveLog ? (
        <div className="tl-live-log">
          <LaneLogView runId={attempt.run_id} />
        </div>
      ) : null}
    </li>
  );
}

/**
 * Attempts that failed back to back, as one row until opened. When they all
 * recorded the same error it is shown once, not once per attempt.
 */
function FailedRunRow({
  row,
  onOpenRunLog,
}: {
  row: Extract<AttemptRowModel, { kind: "failed-run" }>;
  onOpenRunLog: (runId: string) => void;
}) {
  const bodyId = useId();
  const [open, setOpen] = useState(false);
  const seconds = row.attempts.map((attempt) => attempt.duration_seconds).filter((s): s is number => s !== null);
  const shortest = seconds.length ? duration(Math.min(...seconds)) : "";
  const longest = seconds.length ? duration(Math.max(...seconds)) : "";
  const span = shortest === longest ? shortest : `${shortest}–${longest}`;
  const sharedError = row.sameError ? row.attempts[0].error_tail.split("\n").slice(-STDERR_PREVIEW_LINES).join("\n") : "";
  return (
    <li>
      <Button
        variant="plain"
        className="tl-attempt-row tl-failed-run"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen(!open)}
      >
        <span className="tl-agent">
          Attempts {row.first}–{row.last}
          <span className="tl-skill"> · {row.sameError ? "same error" : "each failed"}</span>
        </span>
        <span className="tl-status tl-status--bad">failed ×{row.attempts.length}</span>
        <span className="tl-attempt-time">{span}</span>
        <span className="tl-chevron" aria-hidden>
          {open ? "▾" : "▸"}
        </span>
      </Button>
      {open ? (
        <div id={bodyId}>
          {sharedError ? (
            <pre
              className="tl-stderr scroll-focus-ring"
              role="group"
              aria-label="Stage error output"
              tabIndex={0}
            >
              {sharedError}
            </pre>
          ) : null}
          <ul className="tl-attempts tl-attempts--nested">
            {row.attempts.map((attempt) => (
              <AttemptRow
                key={attempt.run_id}
                attempt={attempt}
                note=""
                showExcerpt={!row.sameError}
                showLiveLog={false}
                onOpenRunLog={onOpenRunLog}
              />
            ))}
          </ul>
        </div>
      ) : null}
    </li>
  );
}

function OutputList({
  outputs,
  ticketId,
  stageName,
}: {
  outputs: readonly TicketArtifactItem[];
  /** The address the reader fills a shortened row in from. */
  ticketId: string;
  stageName?: string;
}) {
  return (
    <ul className="tl-outputs">
      {outputs.map((item) => (
        <li key={item.id}>
          <Button
            variant="plain"
            className={`tl-output${isErrorOutput(item) ? " tl-output--error" : ""}`}
            onClick={() => openOutput(item, { ticketId, stage: stageName })}
          >
            <KindTag item={item} />
            <span className="tl-output-title">{outputTitle(item)}</span>
            <VerdictPill item={item} />
            {/* The fourth AC12 surface, and the one a person lands on first:
                this row renders a document from the same feed as the Outputs
                table, through the same `openOutput`, and carried its
                `freshness` to the reader while showing none of it here — a
                state reachable only by opening the document is "a staleness
                badge the user must navigate to". The SAME component as the
                other three, never a second spelling, and a `<span>` so it stays
                non-interactive content inside this row's button. */}
            {item.freshness ? <DocumentFreshnessChip freshness={item.freshness} /> : null}
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** What else wants a person, before any history. Renders nothing when nothing does. */
function Attention({ ticket, pendingApprovals }: { ticket: TicketDetail; pendingApprovals: number }) {
  const retries = ticket.artifacts?.transient_retries ?? [];
  if (retries.length === 0 && pendingApprovals === 0) return null;

  return (
    <div className="tl-attention">
      {retries.length > 0 ? <RetryCallout notices={retries} /> : null}
      {pendingApprovals > 0 ? (
        <section className="tl-callout tl-callout--warn" aria-label="Approvals waiting">
          <div className="tl-callout-head">
            <span className="tl-callout-title bud">
              {pendingApprovals} approval{pendingApprovals === 1 ? "" : "s"} waiting on you
            </span>
            <Button variant="secondary" compact onClick={() => navigateToTicketTab(ticket.id, "approvals")}>
              Review
            </Button>
          </div>
        </section>
      ) : null}
    </div>
  );
}

/**
 * Stages the control plane re-ran by itself after an infrastructure failure.
 * Not an error — the stage was re-armed, not blocked — but without this a stage
 * that quietly ran five times looks exactly like one that ran once. Grouped by
 * stage: five retries of `implement` is one fact, not five.
 */
function RetryCallout({ notices }: { notices: readonly TransientRetryNotice[] }) {
  const byStage = new Map<string, TransientRetryNotice[]>();
  for (const notice of notices) {
    const bucket = byStage.get(notice.stage_key);
    if (bucket) bucket.push(notice);
    else byStage.set(notice.stage_key, [notice]);
  }
  return (
    <section className="tl-callout tl-callout--warn" aria-label="Automatic retries">
      <div className="tl-callout-head">
        <span className="tl-callout-title bud">Automatic retries</span>
      </div>
      {[...byStage.entries()].map(([stageKey, forStage]) => {
        const latest = forStage[forStage.length - 1];
        return (
          <div key={stageKey} className="tl-retry">
            <div className="tl-callout-meta">
              {stageKey} · {forStage.length}
              {forStage.length === 1 ? " retry" : " retries"}
              {latest.at ? ` · last ${formatLocalTimestamp(latest.at)}` : ""}
            </div>
            <div className="tl-callout-sub">{latest.message || "Re-dispatched after an infrastructure failure."}</div>
          </div>
        );
      })}
    </section>
  );
}
