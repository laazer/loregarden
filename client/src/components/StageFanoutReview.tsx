/**
 * N attempts at one stage, side by side, and the one decision that ends them.
 *
 * The columns are the product: the attempts only mean something next to each
 * other, which is why this is a row of manifests rather than a list you click
 * through one at a time. Every manifest is measured against the same base, so
 * the numbers are comparable.
 *
 * Patches load a file at a time. Opening the comparison would otherwise ship
 * every attempt's entire output before anyone has decided which one they care
 * about — and a fan-out over an implement stage is where those are largest.
 *
 * The two buttons are deliberately asymmetric. Promoting names an attempt;
 * declining names none, and says so, because "none of these" is a real answer
 * and the alternative — leaving the group open — leaks N worktrees.
 *
 * Attempts run in the background, so the group arrives with some still queued
 * or running. Each of those offers Stop, the way out of one that hangs: the
 * server refuses a verdict while any attempt is still working.
 */

import { useState } from "react";

import { api } from "../api/client";
import { describeError, pushToast } from "../state/toastStore";
import {
  stageFanoutApi,
  type FanoutAttempt,
  type FanoutDiff,
  type FanoutGroup,
} from "../lib/stageFanoutApi";
import { Button } from "./ui/Button";
import "./StageFanoutReview.css";

interface Props {
  group: FanoutGroup;
  onSettled: (group: FanoutGroup) => void;
}

const SETTLED_OUTCOMES = new Set(["promoted", "declined", "cancelled", "failed"]);

/** Only a finished, successful attempt is a candidate to keep. */
const PROMOTABLE = new Set(["succeeded"]);

/** Statuses that mean the attempt is still working. */
export const IN_FLIGHT = new Set(["planned", "queued", "running", "awaiting_permission"]);

export function StageFanoutReview({ group, onSettled }: Props) {
  const [busy, setBusy] = useState("");
  const [stopping, setStopping] = useState<Record<string, boolean>>({});
  const [openFile, setOpenFile] = useState<Record<string, string>>({});
  const [patches, setPatches] = useState<Record<string, string>>({});
  // The fetch failure lives in its own map rather than in `patches`: writing an
  // error string there made it the labelled region's content, so an operator who
  // tabbed to "Patch for b.py" was read the fetch error as if it were the diff.
  const [patchErrors, setPatchErrors] = useState<Record<string, string>>({});
  const [fetching, setFetching] = useState<Record<string, boolean>>({});

  const settled = SETTLED_OUTCOMES.has(group.outcome);
  const anyInFlight = group.attempts.some((attempt) => IN_FLIGHT.has(attempt.status));

  const diffFor = (attempt: FanoutAttempt): FanoutDiff | undefined =>
    group.diffs?.find((diff) => diff.attempt_id === attempt.id);

  async function showFile(attempt: FanoutAttempt, path: string) {
    const key = `${attempt.id}:${path}`;
    setOpenFile((current) => ({ ...current, [attempt.id]: path }));
    if (patches[key] !== undefined || fetching[key]) return;
    setFetching((current) => ({ ...current, [key]: true }));
    setPatchErrors((current) => ({ ...current, [key]: "" }));
    try {
      const result = await stageFanoutApi.fileDiff(group.ticket_id, group.id, attempt.id, path);
      setPatches((current) => ({ ...current, [key]: result.patch }));
    } catch (err) {
      setPatchErrors((current) => ({
        ...current,
        [key]: describeError(err, "Could not load this file's diff"),
      }));
    } finally {
      setFetching((current) => ({ ...current, [key]: false }));
    }
  }

  async function settle(action: () => Promise<FanoutGroup>, key: string) {
    setBusy(key);
    try {
      onSettled(await action());
    } catch (err) {
      pushToast({
        tone: "error",
        title: "Could not settle this fan-out",
        message: describeError(err, "The server refused the verdict"),
      });
    } finally {
      setBusy("");
    }
  }

  async function stop(attempt: FanoutAttempt) {
    const runId = attempt.agent_run_id;
    if (!runId || stopping[attempt.id]) return;
    setStopping((current) => ({ ...current, [attempt.id]: true }));
    try {
      const result = await api.cancelRun(runId);
      pushToast(
        result.refusal
          ? {
              tone: "warning",
              title: `${attempt.attempt_name} was not stopped`,
              message: result.refusal,
            }
          : {
              tone: "info",
              title: `Stopping ${attempt.attempt_name}`,
              message: "It is marked failed once its agent exits; then you can decide.",
            },
      );
    } catch (err) {
      pushToast({
        tone: "error",
        title: `Could not stop ${attempt.attempt_name}`,
        message: describeError(err, "The stop request failed"),
      });
      setStopping((current) => ({ ...current, [attempt.id]: false }));
    }
  }

  return (
    <section className="fanout-review" aria-label={`Attempts at stage ${group.stage_key}`}>
      <header className="fanout-review__header">
        <div>
          <span className="fanout-review__title">
            {group.attempts.length} attempts at <code>{group.stage_key}</code>
          </span>
          <span className="fanout-review__hint">
            {settled
              ? `Settled — ${group.outcome}`
              : anyInFlight
                ? "Still running in the background; this updates as each attempt finishes. Nothing can be promoted or discarded until every attempt is in."
                : "Every attempt ran in its own worktree. Promoting one discards the rest."}
          </span>
        </div>
        {!settled && (
          <Button
            variant="secondary"
            compact
            disabled={!!busy || anyInFlight}
            aria-busy={busy === "decline"}
            onClick={() =>
              settle(() => stageFanoutApi.decline(group.ticket_id, group.id), "decline")
            }
          >
            {busy === "decline" ? "Discarding…" : "Keep none"}
          </Button>
        )}
      </header>

      <div className="fanout-review__columns">
        {group.attempts.map((attempt) => {
          const diff = diffFor(attempt);
          const won = group.winner_attempt_id === attempt.id;
          const shown = openFile[attempt.id];
          const status = won ? "promoted" : attempt.status;
          return (
            <article
              key={attempt.id}
              className={`fanout-attempt ${won ? "is-winner" : ""}`.trim()}
              data-testid={`fanout-attempt-${attempt.attempt_index}`}
            >
              <header className="fanout-attempt__header">
                <span className="fanout-attempt__name">{attempt.attempt_name}</span>
                <span className={`fanout-attempt__status is-${status}`}>{status}</span>
              </header>
              <div className="fanout-attempt__meta">
                <code title={attempt.branch}>{attempt.branch || "no branch"}</code>
                {diff ? (
                  <span>
                    {diff.files_changed} file(s){" "}
                    <span className="fanout-attempt__added">+{diff.additions}</span>{" "}
                    <span className="fanout-attempt__removed">−{diff.deletions}</span>
                  </span>
                ) : null}
              </div>

              {attempt.failure_details ? (
                <p className="fanout-attempt__failure">{attempt.failure_details}</p>
              ) : null}

              {!settled && IN_FLIGHT.has(attempt.status) && attempt.agent_run_id ? (
                <Button
                  variant="secondary"
                  compact
                  disabled={!!stopping[attempt.id]}
                  aria-busy={!!stopping[attempt.id]}
                  aria-label={`Stop ${attempt.attempt_name}`}
                  onClick={() => stop(attempt)}
                >
                  {stopping[attempt.id] ? "Stopping…" : "Stop"}
                </Button>
              ) : null}

              {diff?.summary ? (
                <div
                  className="fanout-attempt__summary scroll-focus-ring"
                  role="group"
                  aria-label={`What ${attempt.attempt_name} reported`}
                  tabIndex={0}
                  data-testid={`summary-${attempt.attempt_index}`}
                >
                  {diff.summary}
                </div>
              ) : null}

              <ul className="fanout-attempt__files">
                {(diff?.files ?? []).map((file) => (
                  <li key={file.path}>
                    <button
                      type="button"
                      className={`fanout-attempt__file ${
                        shown === file.path ? "is-open" : ""
                      }`.trim()}
                      onClick={() => showFile(attempt, file.path)}
                    >
                      <span className="fanout-attempt__file-path">{file.path}</span>
                      <span className="fanout-attempt__added">+{file.additions}</span>
                      <span className="fanout-attempt__removed">−{file.deletions}</span>
                    </button>
                  </li>
                ))}
                {(diff?.files ?? []).length === 0 && (
                  <li className="fanout-attempt__empty">
                    {IN_FLIGHT.has(attempt.status)
                      ? "Its changes appear here once it finishes."
                      : "No changes recorded for this attempt."}
                  </li>
                )}
              </ul>

              {shown ? (
                patchErrors[`${attempt.id}:${shown}`] ? (
                  <p className="fanout-attempt__failure" role="alert">
                    {patchErrors[`${attempt.id}:${shown}`]}
                  </p>
                ) : patches[`${attempt.id}:${shown}`] ? (
                  <pre
                    className="fanout-attempt__diff scroll-focus-ring"
                    role="group"
                    aria-label={`Patch for ${shown}`}
                    tabIndex={0}
                    data-testid={`patch-${attempt.attempt_index}`}
                  >
                    {patches[`${attempt.id}:${shown}`]}
                  </pre>
                ) : patches[`${attempt.id}:${shown}`] !== undefined ? (
                  <p className="fanout-attempt__empty">
                    {shown} has no changes in this attempt.
                  </p>
                ) : (
                  <p className="fanout-attempt__empty">Loading the patch for {shown}…</p>
                )
              ) : null}

              {!settled && (
                <Button
                  variant="primary"
                  compact
                  className="fanout-attempt__promote"
                  aria-busy={busy === attempt.id}
                  disabled={!!busy || !PROMOTABLE.has(attempt.status) || !attempt.branch}
                  title={
                    PROMOTABLE.has(attempt.status)
                      ? "Merge this attempt and discard the others"
                      : `An attempt that is ${attempt.status} cannot be promoted`
                  }
                  onClick={() =>
                    settle(
                      () => stageFanoutApi.promote(group.ticket_id, group.id, attempt.id),
                      attempt.id,
                    )
                  }
                >
                  {busy === attempt.id ? "Promoting…" : "Promote this one"}
                </Button>
              )}
            </article>
          );
        })}
      </div>
    </section>
  );
}
