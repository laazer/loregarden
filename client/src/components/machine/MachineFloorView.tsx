/**
 * The Machine Floor: who is working right now, and which of them is stuck
 * waiting for you.
 *
 * `lg-hive-workplace-900`. It is machine-wide rather than per-ticket or
 * per-workspace, because the slot pool is machine-wide and `QueueStatusContext`
 * refuses to slice it: all four active workspaces show at once and each row
 * names its own. It is **read-only** — the controls that start and stop lanes
 * are on Lanes, and a read-only surface that grows a Retry has stopped
 * answering its question.
 *
 * Its data boundary is `useQueueStatus()`, the one app-wide subscription mounted
 * above the layout, so arriving from another page the runs are already held and
 * there is nothing to wait for.
 *
 * The five states, each decided:
 *
 *  - **loading** — the static furniture with nobody at the desks and a
 *    three-row skeleton where the list goes. No spinner: the floor's shape is
 *    known before the data lands.
 *  - **empty** (the common case; two runs live at measurement and empty
 *    overnight) — a sentence naming zero runs, over an office with nobody at
 *    the desks.
 *  - **error over content** — one toast on the transition, a badge holding the
 *    last successful update, the floor dimmed, and every character's activity
 *    rendered as "no current activity" so a stalled feed cannot read as twelve
 *    busy agents.
 *  - **error with nothing ever received** — `LoadFailed` in the floor's place,
 *    with no toast repeating it, because otherwise a cold failure renders as a dimmed empty office
 *    with a badge, which is exactly what empty must be distinguishable from.
 *  - **keyboard** — the list is the path to the floor: each row a tab stop in
 *    feed order, the characters carrying the same name with `tabIndex={-1}`.
 */

import { useCallback, useEffect, useMemo, useRef } from "react";
import { Link } from "react-router-dom";

import { HiveClockProvider } from "../dashboard/hive/HiveClock";
import { HiveCssFloor } from "../dashboard/hive/HiveCssFloor";
import { hiveBodiesFromRuns, type HiveRunBody } from "../../lib/hive/runBodies";
import { buildHiveWorld } from "../../lib/hive/worldModel";
import { navigateToTicket } from "../../lib/useAppNavigation";
import { useQueueStatus } from "../../state/QueueStatusContext";
import { failureReason } from "../../lib/failureReason";
import { pushToast } from "../../state/toastStore";
import { useUiStore } from "../../state/uiStore";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { Button } from "../ui/Button";
import { MachineFloorList, opensInbox } from "./MachineFloorList";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import "./MachineFloorView.css";

/** The question this surface answers, in the operator's own words. */
export const MACHINE_FLOOR_QUESTION =
  "Who is working right now, and which of them is stuck waiting for you?";

/** Where a character's click came from, so focus goes back to it. */
type Opener = { runId: string; origin: "row" | "character" };

/** `HH:MM:SS` in the operator's own clock. Pinned, so it does not tick. */
function clockTime(at: number): string {
  const when = new Date(at);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(when.getHours())}:${pad(when.getMinutes())}:${pad(when.getSeconds())}`;
}

export function MachineFloorView() {
  const { activeRuns, loading, error, failure, reload } = useQueueStatus();
  const hiveSkin = useUiStore((s) => s.hiveSkin);
  const inboxOpen = useUiStore((s) => s.inboxOpen);
  const inboxFocusRun = useUiStore((s) => s.inboxFocusRun);
  const setInboxOpen = useUiStore((s) => s.setInboxOpen);
  const setInboxFocusRun = useUiStore((s) => s.setInboxFocusRun);

  const view = useRef<HTMLDivElement>(null);
  const rows = useRef(new Map<string, HTMLElement>());
  const opener = useRef<Opener | null>(null);
  const previousDesks = useRef<Record<string, number>>({});
  const everHadRuns = useRef(false);
  const lastGoodAt = useRef<number | null>(null);
  const staleSince = useRef<number | null>(null);
  const reportedError = useRef<string | null>(null);

  // One instant per feed, not per render: liveness and elapsed must not drift
  // between a row and the character beside it, and a fresh `Date.now()` on
  // every render would rebuild the world model for nothing.
  const feedClock = useRef({ runs: activeRuns, at: Date.now() });
  if (feedClock.current.runs !== activeRuns) {
    feedClock.current = { runs: activeRuns, at: Date.now() };
  }
  const now = feedClock.current.at;
  const bodies = useMemo(() => hiveBodiesFromRuns(activeRuns, now), [activeRuns, now]);

  // Read during render because the warm/cold decision has to be made in the
  // same render as the data it is about: an effect would show the cold pane for
  // one frame over runs the operator could already read.
  if (bodies.length > 0) everHadRuns.current = true;
  if (error) {
    if (staleSince.current === null) staleSince.current = lastGoodAt.current ?? now;
  } else {
    staleSince.current = null;
    lastGoodAt.current = now;
  }

  const coldFailure = Boolean(error) && !everHadRuns.current;
  const staleOverContent = Boolean(error) && !coldFailure;
  const showSkeleton = loading && !coldFailure && bodies.length === 0;

  // A stalled feed is not twelve busy agents: over existing content every
  // body's liveness is forced to stale, which is what makes the characters
  // read "no current activity" and drop their poses.
  const shown = useMemo(
    () =>
      staleOverContent
        ? bodies.map((body): HiveRunBody => ({ ...body, liveness: "stale" }))
        : bodies,
    [bodies, staleOverContent],
  );

  const model = useMemo(
    () =>
      buildHiveWorld(shown, {
        skin: hiveSkin,
        previousDesks: previousDesks.current,
      }),
    [shown, hiveSkin],
  );
  useEffect(() => {
    previousDesks.current = model.deskIndices;
  }, [model]);

  const running = bodies.filter((body) => body.status === "running").length;
  const awaiting = bodies.filter(opensInbox).length;

  // Once per episode, on the transition in. The feed's fallback re-reads every
  // 5s, so a toast per poll would be its own defect.
  useEffect(() => {
    const previous = reportedError.current;
    reportedError.current = error;
    if (error && !previous && !coldFailure) {
      pushToast({ tone: "error", title: "The floor stopped updating", message: failureReason(failure) });
    }
  }, [error, failure, coldFailure]);

  const registerRow = useCallback((id: string, element: HTMLElement | null) => {
    if (element === null) rows.current.delete(id);
    else rows.current.set(id, element);
  }, []);

  const characterFor = useCallback((runId: string): HTMLElement | null => {
    const host = view.current;
    if (!host) return null;
    return (
      [...host.querySelectorAll<HTMLElement>('[data-testid="floor-character"]')].find(
        (element) => element.dataset.runId === runId,
      ) ?? null
    );
  }, []);

  const activate = useCallback(
    (body: HiveRunBody, origin: Opener["origin"]) => {
      if (opensInbox(body)) {
        opener.current = { runId: body.id, origin };
        setInboxFocusRun({
          runId: body.id,
          ticketId: body.ticketId,
          workspaceSlug: body.workspaceSlug,
          agentId: body.agentId,
          stageKey: body.stageKey,
          ticketTitle: body.ticketTitle,
          status: body.status,
        });
        setInboxOpen(true);
        return;
      }
      // No ticket is a no-op, not a toast: the feed carried no id, and saying so
      // every time a character is clicked is noise about nothing the operator
      // can act on.
      if (body.ticketId === "") return;
      navigateToTicket(body.ticketId);
    },
    [setInboxFocusRun, setInboxOpen],
  );

  // Focus comes back to whatever opened the drawer, row or character.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (inboxOpen) {
      wasOpen.current = true;
      return;
    }
    if (!wasOpen.current) return;
    wasOpen.current = false;
    const from = opener.current;
    opener.current = null;
    if (!from) return;
    const element = from.origin === "row" ? rows.current.get(from.runId) : characterFor(from.runId);
    element?.focus();
  }, [characterFor, inboxOpen]);

  const jumpToAwaiting = () => {
    const first = shown.find(opensInbox);
    if (!first) return;
    rows.current.get(first.id)?.focus();
  };

  return (
    <div className="machine-floor" data-testid="machine-floor" ref={view}>
      <div className="machine-floor__head">
        <h2 className="machine-floor__question">{MACHINE_FLOOR_QUESTION}</h2>
        {staleOverContent && staleSince.current !== null ? (
          // Not a live region, deliberately: `StaleReadNotice`'s docblock has the
          // reasoning — repeating text in a 5s live region denies a
          // screen-reader user the surface. The time is the last SUCCESSFUL
          // update, so it is constant through one episode.
          <span className="machine-floor__stale" data-testid="floor-stale-badge">
            {`Stale — last updated ${clockTime(staleSince.current)}`}
          </span>
        ) : null}
      </div>

      {coldFailure ? (
        <LoadFailed what="The floor" error={failure} onRetry={reload} />
      ) : (
        <>
          <p className="machine-floor__summary" data-testid="floor-summary">
            <span className="machine-floor__count">{`${running} running`}</span>
            <span className="machine-floor__sep" aria-hidden>
              {" · "}
            </span>
            <Button
              variant="plain"
              className="machine-floor__awaiting"
              data-testid="floor-awaiting-jump"
              disabled={awaiting === 0}
              onClick={jumpToAwaiting}
            >
              {`${awaiting} awaiting you`}
            </Button>
          </p>

          {/* The office draws itself into a sized, relatively-positioned host:
              `.hive-css` is `position: absolute; inset: 0` and reads the host as
              its CSS container, so without one every sprite falls into document
              flow. */}
          <div className="machine-floor__office">
            {/* The floor takes its clock as input (lg-hive-office-2869): here
                that is the wall clock, so a remount resumes mid-animation
                rather than restarting every flight. */}
            <HiveClockProvider speedMultiplier={1} timelineKey="machine-floor">
              <HiveCssFloor
                model={model}
                dimmed={staleOverContent}
                onActivateBody={(agent) => activate(agent.body, "character")}
              />
            </HiveClockProvider>
          </div>

          {model.withoutDesk > 0 ? (
            <p className="machine-floor__surplus">{`+${model.withoutDesk} without a desk`}</p>
          ) : null}

          {showSkeleton ? (
            <PaneSkeleton variant="list" rows={3} label="Loading the floor…" />
          ) : shown.length === 0 ? (
            <NothingYet
              line
              title="No agents are running"
              action={
                <Link className="btn-secondary" to="/machine/lanes">
                  Start a ticket in Lanes
                </Link>
              }
            />
          ) : (
            <MachineFloorList
              bodies={shown}
              onActivate={(body) => activate(body, "row")}
              openRunId={inboxOpen ? (inboxFocusRun?.runId ?? null) : null}
              registerRow={registerRow}
            />
          )}
        </>
      )}
    </div>
  );
}
