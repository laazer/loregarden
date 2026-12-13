import { Link } from "react-router-dom";

import type { CanaryNight, WorkspaceCanaries } from "../../api/canaryApi";
import { ticketPath } from "../../lib/appNavigation";
import { canaryOffReason, canaryOutcome, canaryStartTime, shortNight } from "../../lib/canaryStatus";
import "./Canary.css";

const GLYPH = { ok: "✓", bad: "✗", warn: "–", neutral: "◷" } as const;

/** One night's result as a word with a glyph, so it never rests on color alone. */
export function CanaryOutcomeLabel({ night }: { night: CanaryNight }) {
  const outcome = canaryOutcome(night);
  return (
    <span className={`canary-outcome canary-outcome--${outcome.tone}`}>
      <span aria-hidden="true">{GLYPH[outcome.tone]}</span> {outcome.word}
      {outcome.where ? ` ${outcome.where}` : ""}
    </span>
  );
}

/** The last nights, oldest left: a run of ✗ reads as "failing since", one ✗ as a blip. */
export function CanaryNightsStrip({ nights }: { nights: CanaryNight[] }) {
  const oldestFirst = [...nights].reverse();
  const first = oldestFirst[0];
  const last = oldestFirst[oldestFirst.length - 1];
  return (
    <div className="canary-strip-wrap">
      <ol className="canary-strip" aria-label={`Last ${nights.length} nights`}>
        {oldestFirst.map((night) => {
          const outcome = canaryOutcome(night);
          const label = `${night.night}: ${outcome.word}${outcome.where ? ` ${outcome.where}` : ""}`;
          return (
            <li key={night.night} className={`canary-mark canary-mark--${outcome.tone}`}>
              <span aria-hidden="true">{GLYPH[outcome.tone]}</span>
              <span className="canary-sr-only">{label}</span>
            </li>
          );
        })}
      </ol>
      <span className="canary-strip-range" aria-hidden="true">
        {shortNight(first.night)} – {shortNight(last.night)}
      </span>
    </div>
  );
}

/** A cause in the stopping code's own words; its `backticked` names render as code. */
export function CanaryCause({ text, className }: { text: string; className?: string }) {
  const parts = text.split("`");
  return (
    <p className={className}>
      {parts.map((part, i) => {
        if (i % 2 === 0) return part;
        // An unpaired last backtick stays text, backtick and all: only a closed span is code.
        return i < parts.length - 1 ? <code key={i}>{part}</code> : `\`${part}`;
      })}
    </p>
  );
}

/** Why no workspace's canary runs on this server, said once above the table rather than in every row. */
export function serverWideOff(histories: readonly WorkspaceCanaries[]): string | null {
  const first = histories[0];
  if (!first || first.switch === "on" || first.switch === "off_for_workspace") return null;
  return canaryOffReason(first.switch);
}

/**
 * The night's ticket: a link while it exists, its id marked purged once it is
 * gone (a pass purges its own; a failure's is kept until someone clears it).
 */
export function CanaryTicket({ night }: { night: CanaryNight }) {
  if (night.ticket_id) {
    return (
      <Link className="canary-ticket" to={ticketPath(night.ticket_id)}>
        {night.ticket_external_id || "Open its ticket"}
      </Link>
    );
  }
  if (!night.ticket_external_id) return null;
  return <span className="canary-ticket canary-ticket--gone">{night.ticket_external_id} (purged)</span>;
}

interface CanaryCellProps {
  history: WorkspaceCanaries | undefined;
  /** True while the history has not loaded; false once it has, or failed. */
  loading: boolean;
  failed: boolean;
}

/**
 * The Workspaces table's Canary column: last night's result, where it stopped
 * and why, the ticket it left to diagnose, and the nights before it. A reason
 * that holds for every workspace (`serverWideOff`) is the table's to say once.
 */
export function CanaryCell({ history, loading, failed }: CanaryCellProps) {
  if (failed) return <span className="canary-muted">Not loaded</span>;
  if (loading || !history) return <span className="canary-muted" aria-label="Loading canary history">…</span>;
  const off = history.switch === "off_for_workspace" ? canaryOffReason(history.switch) : null;
  const latest = history.nights[0];
  if (!latest) {
    const none = history.switch === "on" ? `Not run yet; the first starts at ${canaryStartTime(history.utc_hour)}.` : "None yet.";
    return <span className="canary-muted">{off ?? none}</span>;
  }
  return (
    <div>
      <CanaryOutcomeLabel night={latest} />
      <span className="canary-night"> · {latest.night}</span>
      {latest.status === "failed" && latest.cause ? <CanaryCause className="canary-cause" text={latest.cause} /> : null}
      {latest.status !== "passed" ? <CanaryTicket night={latest} /> : null}
      {off ? <p className="canary-muted">{off}</p> : null}
      {history.nights.length > 1 ? <CanaryNightsStrip nights={history.nights} /> : null}
    </div>
  );
}
