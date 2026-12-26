import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../../api/client";
import { wakeWait, type WaitDetail, type WaitingRow } from "../../api/waitingApi";
import { reviewPathForApproval, ticketPath } from "../../lib/appNavigation";
import {
  PULL_REQUEST_PLACEHOLDER,
  editReasonPatch,
  moveDatePatch,
  reasonEditRefusal,
  tomorrowIso,
} from "../../lib/waitEdits";
import { describeError, pushToast } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { Textarea } from "../ui/Textarea";
import { AwaitedPullRequestLine } from "./AwaitedPullRequestLine";

type Action = "wake" | "date" | "reason";

const IN_FLIGHT: Record<Action, string> = {
  wake: "waking…",
  date: "moving the date…",
  reason: "saving the wait…",
};

const FAILED: Record<Action, string> = {
  wake: "Could not wake it",
  date: "Could not move the date",
  reason: "Could not save the wait",
};

function whenLabel(wait: WaitDetail): string | null {
  const day = wait.wake_on ?? wait.wake_at;
  if (!day) return null;
  const at = wait.wake_on
    ? new Date(`${wait.wake_on}T00:00:00`)
    : new Date(day);
  return at.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

/**
 * One parked ticket's own wait, with what a person can do about it: wake it
 * now (the primary action), move its date, or say what it waits for. Each
 * action shows itself in flight, and a failure stays on the row with a retry.
 */
function OwnWaitRow({
  row,
  wait,
  onChanged,
}: {
  row: WaitingRow;
  wait: WaitDetail;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState<"date" | "reason" | null>(null);
  const [day, setDay] = useState(wait.wake_on ?? "");
  const [reason, setReason] = useState(wait.reason);
  const [pullRequest, setPullRequest] = useState(wait.pull_request?.ref ?? "");
  const [busy, setBusy] = useState<Action | null>(null);
  const [failed, setFailed] = useState<{ action: Action; message: string } | null>(null);
  const [woken, setWoken] = useState(false);

  const run = async (action: Action) => {
    setBusy(action);
    setFailed(null);
    try {
      if (action === "wake") {
        await wakeWait(wait.id);
        setWoken(true);
      } else if (action === "date") {
        await api.updateTicket(row.ticket.id, moveDatePatch(wait, day));
        setEditing(null);
      } else {
        await api.updateTicket(row.ticket.id, editReasonPatch(wait, reason, pullRequest));
        setEditing(null);
      }
      onChanged();
    } catch (error) {
      const message = describeError(error, FAILED[action]);
      setFailed({ action, message });
      pushToast({ tone: "error", title: `${FAILED[action]}: ${row.ticket.external_id}`, message });
    } finally {
      setBusy(null);
    }
  };

  const refusal = reasonEditRefusal(wait);
  const when = whenLabel(wait);
  const locked = busy !== null || woken;

  return (
    <li className={`waiting-row${wait.overdue ? " waiting-row--overdue" : ""}`} aria-busy={busy !== null}>
      <div className="waiting-row-head">
        <Link className="waiting-row-ticket" to={ticketPath(row.ticket.id)} title={row.ticket.external_id}>
          {row.ticket.external_id}
        </Link>
        <span className="waiting-row-title">{row.ticket.title}</span>
        {when ? (
          <span className="waiting-row-when" title={when}>
            {wait.overdue ? `was due ${when}` : when}
          </span>
        ) : null}
      </div>
      <p className="waiting-row-text">
        {wait.reason}
        {wait.waits_for ? (
          <>
            {" "}
            (waits for{" "}
            <Link to={ticketPath(wait.waits_for.id)}>{wait.waits_for.external_id}</Link>)
          </>
        ) : null}
      </p>
      {wait.pull_request ? <AwaitedPullRequestLine pr={wait.pull_request} /> : null}

      {editing === "date" ? (
        <div className="waiting-row-edit">
          <label className="waiting-row-edit-label">
            Wake on
            <Input
              type="date"
              min={tomorrowIso()}
              value={day}
              disabled={locked}
              onChange={(e) => setDay(e.target.value)}
            />
          </label>
          <Button variant="primary" compact disabled={locked || !day} onClick={() => run("date")}>
            Save date
          </Button>
          <Button variant="secondary" compact disabled={locked} onClick={() => setEditing(null)}>
            Cancel
          </Button>
        </div>
      ) : null}
      {editing === "reason" ? (
        <div className="waiting-row-edit">
          <label className="waiting-row-edit-label waiting-row-edit-label--row">
            What is it waiting for?
            <Textarea
              rows={2}
              value={reason}
              disabled={locked}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          {wait.waits_for ? null : (
            <label className="waiting-row-edit-label waiting-row-edit-label--row">
              Until this pull request merges (optional)
              <Input
                value={pullRequest}
                disabled={locked}
                placeholder={PULL_REQUEST_PLACEHOLDER}
                onChange={(e) => setPullRequest(e.target.value)}
              />
            </label>
          )}
          <Button
            variant="primary"
            compact
            disabled={locked || !reason.trim()}
            onClick={() => run("reason")}
          >
            Save wait
          </Button>
          <Button variant="secondary" compact disabled={locked} onClick={() => setEditing(null)}>
            Cancel
          </Button>
        </div>
      ) : null}

      {editing === null ? (
        <div className="waiting-row-actions">
          <Button variant="primary" compact disabled={locked} onClick={() => run("wake")}>
            Wake now
          </Button>
          <Button
            variant="secondary"
            compact
            disabled={locked}
            aria-expanded={false}
            onClick={() => setEditing("date")}
          >
            {when ? "Move date" : "Set a date"}
          </Button>
          <Button
            variant="secondary"
            compact
            disabled={locked || refusal !== null}
            title={refusal ?? undefined}
            aria-expanded={false}
            onClick={() => setEditing("reason")}
          >
            Edit wait
          </Button>
        </div>
      ) : null}

      {busy ? (
        <p className="waiting-row-status" role="status">
          {IN_FLIGHT[busy]}
        </p>
      ) : null}
      {woken ? (
        <p className="waiting-row-status" role="status">
          Woken: back in the backlog
        </p>
      ) : null}
      {failed ? (
        <div className="waiting-row-error" role="alert">
          <span>{failed.message}</span>
          <Button variant="secondary" compact onClick={() => run(failed.action)}>
            Retry
          </Button>
        </div>
      ) : null}
    </li>
  );
}

/** A wait the page reports but does not own: the action is to open what holds it. */
function ReportedRow({ row, workspaceSlug }: { row: WaitingRow; workspaceSlug: string }) {
  const answer = row.source === "question" && row.approval_id;
  return (
    <li className="waiting-row">
      <div className="waiting-row-head">
        <Link className="waiting-row-ticket" to={ticketPath(row.ticket.id)} title={row.ticket.external_id}>
          {row.ticket.external_id}
        </Link>
        <span className="waiting-row-title">{row.ticket.title}</span>
        {row.held_count ? (
          <span className="waiting-row-count" aria-label={`${row.held_count} tickets wait for it`}>
            {row.held_count}
          </span>
        ) : null}
      </div>
      <p className="waiting-row-text">{row.text}</p>
      {answer ? (
        <div className="waiting-row-actions">
          <Link
            className="btn-secondary btn-compact"
            to={reviewPathForApproval({ id: row.approval_id!, workspace_slug: workspaceSlug })}
          >
            Answer
          </Link>
        </div>
      ) : null}
    </li>
  );
}

export function WaitRow({
  row,
  workspaceSlug,
  onChanged,
}: {
  row: WaitingRow;
  workspaceSlug: string;
  onChanged: () => void;
}) {
  return row.wait ? (
    <OwnWaitRow row={row} wait={row.wait} onChanged={onChanged} />
  ) : (
    <ReportedRow row={row} workspaceSlug={workspaceSlug} />
  );
}
