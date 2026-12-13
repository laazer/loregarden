/**
 * Where a fan-out is started and where its verdict is given.
 *
 * Deliberately understated: N attempts cost N times the tokens, so this offers
 * one stage at a time and says what it will spend rather than presenting
 * itself as a normal way to run a stage. The narrow case it exists for — a
 * hard implement stage, or one that has already burned a rework cycle — is
 * stated in the panel itself so nobody has to go and read the ticket.
 *
 * While a fan-out is unsettled the launcher is gone: the outstanding decision
 * is the only thing to do next.
 *
 * Launching returns as soon as the attempts are queued; they run for minutes in
 * the background. So the open group is read again every few seconds while any
 * attempt is still queued or running, and the polling stops once all are in.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { StageFanoutReview, IN_FLIGHT } from "./StageFanoutReview";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { describeError, pushToast } from "../state/toastStore";
import { stageFanoutApi, type FanoutGroup, type FanoutList } from "../lib/stageFanoutApi";
import { Button } from "./ui/Button";
import { Select } from "./ui/Select";
import { StaleReadNotice } from "./ui/StaleReadNotice";
import "./StageFanoutPanel.css";

interface StageOption {
  key: string;
  name: string;
}

interface Props {
  ticketId: string;
  stages: StageOption[];
}

const ATTEMPT_CHOICES = [2, 3, 4, 5];

/** How often an open group is re-read while an attempt is still working. */
export const FANOUT_POLL_MS = 3000;

const anyInFlight = (group: FanoutGroup | undefined) =>
  !!group && group.attempts.some((attempt) => IN_FLIGHT.has(attempt.status));

export function StageFanoutPanel({ ticketId, stages }: Props) {
  const qc = useQueryClient();
  const [stageKey, setStageKey] = useState(stages[0]?.key ?? "");
  const [attempts, setAttempts] = useState(2);
  const [launching, setLaunching] = useState(false);

  const list = useQuery<FanoutList>({
    queryKey: ["stage-fanout", ticketId],
    queryFn: () => stageFanoutApi.list(ticketId),
    enabled: !!ticketId,
  });

  const openId = list.data?.open_group_id ?? null;
  const listed = list.data?.groups.find((group) => group.id === openId);

  const live = useQuery<FanoutGroup>({
    queryKey: ["stage-fanout", ticketId, openId],
    queryFn: () => stageFanoutApi.read(ticketId, openId as string),
    enabled: !!openId,
    // The list's copy seeds it, so the review is on screen before the first poll.
    initialData: listed,
    refetchInterval: (query) => (anyInFlight(query.state.data) ? FANOUT_POLL_MS : false),
  });

  const open = live.data ?? listed;
  // Seeded from the list, so a failed poll always has content to keep: it is
  // reported beside the attempts, never in place of them.
  const liveFailure = usePolledReadFailure(live, openId, !!open);

  async function launch() {
    if (!stageKey || launching) return;
    setLaunching(true);
    try {
      const group = await stageFanoutApi.launch(ticketId, {
        stage_key: stageKey,
        attempt_count: attempts,
      });
      pushToast({
        tone: "success",
        title: `Started ${group.attempts.length} attempts at ${group.stage_key}`,
        message: "They run in the background; this panel updates as each one finishes.",
      });
      await qc.invalidateQueries({ queryKey: ["stage-fanout", ticketId] });
    } catch (err) {
      pushToast({
        tone: "error",
        title: "Could not start the fan-out",
        message: describeError(err, "The server refused the launch"),
      });
    } finally {
      setLaunching(false);
    }
  }

  function settled() {
    void qc.invalidateQueries({ queryKey: ["stage-fanout", ticketId] });
  }

  return (
    <section className="fanout-panel" aria-label="Competing attempts">
      <header>
        <span className="fanout-panel__title">Competing attempts</span>
        <span className="fanout-panel__hint">
          Runs one stage several times in separate worktrees and keeps one. Worth the N× tokens on a
          hard stage, or one that has already been reworked — not as a default.
        </span>
      </header>

      {list.isPending ? (
        // Plain text, not a `role="status"` skeleton: the panel sits in a
        // collapsed <details> on the timeline, whose own loading line is the
        // one announcement that page should make.
        <p className="fanout-panel__history">Loading this ticket's fan-outs…</p>
      ) : list.isError ? (
        <div className="fanout-panel__error" role="alert">
          {describeError(list.error, "Could not load this ticket's fan-outs")}{" "}
          <Button variant="secondary" compact onClick={() => void list.refetch()}>
            Try again
          </Button>
        </div>
      ) : open ? (
        <>
          {liveFailure.stale ? (
            <StaleReadNotice
              lead="These attempts may be out of date — the last refresh failed; retrying every few seconds."
              error={liveFailure.stale.error}
              fallback="The server did not answer."
              testId="fanout-refresh-failed"
            />
          ) : null}
          <StageFanoutReview group={open} onSettled={settled} />
        </>
      ) : (
        <div className="fanout-panel__launcher">
          <label>
            Stage
            <Select value={stageKey} onChange={(event) => setStageKey(event.target.value)}>
              {stages.map((stage) => (
                <option key={stage.key} value={stage.key}>
                  {stage.name}
                </option>
              ))}
            </Select>
          </label>
          <label>
            Attempts
            <Select
              value={attempts}
              onChange={(event) => setAttempts(Number(event.target.value))}
              aria-label="Attempts"
            >
              {ATTEMPT_CHOICES.map((count) => (
                <option key={count} value={count}>
                  {count}
                </option>
              ))}
            </Select>
          </label>
          <Button
            variant="secondary"
            compact
            disabled={launching || !stageKey}
            aria-busy={launching}
            onClick={launch}
          >
            {launching ? `Starting ${attempts} attempts…` : `Run ${attempts} attempts`}
          </Button>
        </div>
      )}

      {list.data && list.data.groups.length > 0 && !open ? (
        <p className="fanout-panel__history">
          {list.data.groups.length} settled fan-out(s) on this ticket — last one{" "}
          {list.data.groups[0].outcome} on <code>{list.data.groups[0].stage_key}</code>.
        </p>
      ) : null}
    </section>
  );
}
