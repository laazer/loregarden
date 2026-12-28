import type { DriveCondition, DriveWake, DriveWakeOutcome } from "../../api/driveTypes";
import { DRIVE_OUTCOME_LABEL, DRIVE_TRIGGER_LABEL, DRIVE_TRIGGER_ORDER } from "../../api/driveTypes";
import { ledgerDelta, otherChanges } from "../../lib/driveWake";
import type { StatusTone } from "../../lib/statusTone";
import { StatusChip } from "../ui/StatusChip";
import { MarkdownContent } from "./MarkdownContent";
import { relativeTime } from "./relativeTime";
import "./DriveActivityRow.css";

const OUTCOME_TONE: Record<DriveWakeOutcome, StatusTone> = {
  running: "run",
  progress: "done",
  no_progress: "wait",
  failed: "bad",
  stopped_finished: "done",
  stopped_no_progress: "you",
  stopped_no_thread: "you",
};

/** Conditions named per trigger before "and N more", as the Finish card names gaps. */
const NAMED = 4;

/**
 * The stall conditions, grouped by trigger with a count. The first wake after
 * Drive goes on names every stall already there: 42 on init-pre-tinkercg-3,
 * 37 of them done items with no landing recorded.
 */
function ConditionGroups({ conditions }: { conditions: DriveCondition[] }) {
  if (!conditions.length) return <p className="lg-drive-row-note">No conditions recorded.</p>;
  const triggers = DRIVE_TRIGGER_ORDER.filter((t) => conditions.some((c) => c.trigger === t));
  return (
    <ul>
      {triggers.map((trigger) => {
        const group = conditions.filter((c) => c.trigger === trigger);
        if (group.length === 1) return <li key={trigger}>{group[0].label}</li>;
        return (
          <li key={trigger}>
            {DRIVE_TRIGGER_LABEL[trigger]} ({group.length})
            <ul>
              {group.slice(0, NAMED).map((c) => (
                <li key={c.key}>{c.label}</li>
              ))}
              {group.length > NAMED ? (
                <li className="lg-drive-row-note">and {group.length - NAMED} more</li>
              ) : null}
            </ul>
          </li>
        );
      })}
    </ul>
  );
}

/**
 * A turn Drive woke the thread for, drawn as one line rather than a full
 * reply: what woke it, what it moved, and how the done ledger changed. The
 * operator expands it to read the reply. Self-driven turns arrive unasked,
 * sometimes several in an evening, and at full size they would bury the
 * operator's own conversation.
 *
 * States: in flight (a reply whose wake has not settled reads "Working"; the
 * live turn itself shows in the thread's thinking stream); empty (no write
 * calls recorded says so, rather than an empty list); error (a failed turn
 * reads "Failed" and opens on the reply that says why); keyboard (a native
 * disclosure: Tab reaches the summary, Enter or Space opens it).
 */
export function DriveActivityRow({
  wake,
  content,
  messageId,
}: {
  wake: DriveWake;
  /** The woken turn's reply. */
  content: string;
  messageId: string;
}) {
  const trigger = wake.trigger ? DRIVE_TRIGGER_LABEL[wake.trigger] : "Work stalled";
  const moves = wake.moves;
  const changes = otherChanges(wake.ledger_before, wake.ledger_after);
  const failed = wake.outcome === "failed";
  return (
    <div className="lg-chat-turn lg-drive-row" data-message-id={messageId}>
      <details className="lg-drive-row-details" open={failed || undefined}>
        <summary className="lg-drive-row-summary">
          <span className="lg-drive-row-kicker">Baxter woke</span>
          <span className="lg-drive-row-trigger">{trigger}</span>
          <span className="lg-drive-row-moves">
            {moves.length ? `${moves.length} move${moves.length === 1 ? "" : "s"}` : "no moves"}
          </span>
          <span className="lg-drive-row-delta">
            {ledgerDelta(wake.ledger_before, wake.ledger_after)}
          </span>
          <StatusChip tone={OUTCOME_TONE[wake.outcome]} label={DRIVE_OUTCOME_LABEL[wake.outcome]} />
          <time className="lg-drive-row-time" dateTime={wake.created_at}>
            {relativeTime(wake.created_at)}
          </time>
        </summary>
        <div className="lg-drive-row-body">
          <h4>What woke it</h4>
          <ConditionGroups conditions={wake.conditions} />
          <h4>Moves</h4>
          {moves.length ? (
            <ol>
              {moves.map((move, i) => (
                <li key={`${i}-${move}`} className="lg-drive-row-move">
                  {move}
                </li>
              ))}
            </ol>
          ) : (
            <p className="lg-drive-row-note">
              No write calls recorded: the turn read and reported, and changed nothing.
            </p>
          )}
          {changes.length ? <p className="lg-drive-row-note">Also: {changes.join("; ")}.</p> : null}
          <h4>Reply</h4>
          {content ? (
            <MarkdownContent content={content} />
          ) : (
            <p className="lg-drive-row-note">The turn left no reply.</p>
          )}
        </div>
      </details>
    </div>
  );
}
