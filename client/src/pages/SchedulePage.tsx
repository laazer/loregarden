import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { fetchWaitingBoard, waitingBoardKey, type WaitingBoard } from "../api/waitingApi";
import { PageTopbar } from "../components/TopbarPageSlot";
import { Button } from "../components/ui/Button";
import { WaitingCalendar } from "../components/waiting/WaitingCalendar";
import { WaitingGroups } from "../components/waiting/WaitingGroups";
import { WaitRow } from "../components/waiting/WaitRow";
import { pathForPage } from "../lib/appNavigation";
import { useSidebarWorkspaceSlug } from "../state/SidebarWorkspaceContext";
import { describeError, pushToast } from "../state/toastStore";
import "./SchedulePage.css";

function waitingCount(board: WaitingBoard): number {
  return board.dated.length + Object.values(board.groups).reduce((n, rows) => n + rows.length, 0);
}

/** The month's shape while the board loads, so the page does not jump when it lands. */
function SkeletonGrid() {
  return (
    <div className="waiting-skeleton" aria-hidden>
      {Array.from({ length: 42 }, (_, i) => (
        <div key={i} className="waiting-skeleton-cell" />
      ))}
    </div>
  );
}

/**
 * "What is waiting, on what, and when do I look again?"
 *
 * The workspace's schedule. Today it holds waits; the calendar is the place
 * other dated things in the workspace (scheduled jobs) will join.
 *
 * Dated waits sit on a month grid on the day they wake; everything undated is
 * grouped by who can move it: you, another ticket, or someone outside. Waits
 * whose day has passed without the sweep waking them are pinned at the top.
 * The primary action on a wait is to wake it now.
 */
export function SchedulePage() {
  const slug = useSidebarWorkspaceSlug();
  const queryClient = useQueryClient();
  const board = useQuery({
    queryKey: waitingBoardKey(slug),
    queryFn: () => fetchWaitingBoard(slug),
    enabled: Boolean(slug),
  });
  const onChanged = () => void queryClient.invalidateQueries({ queryKey: waitingBoardKey(slug) });

  // One toast per failure, not one per render.
  const toasted = useRef<unknown>(null);
  useEffect(() => {
    if (board.error && toasted.current !== board.error) {
      toasted.current = board.error;
      pushToast({
        tone: "error",
        title: "Could not load what is waiting",
        message: describeError(board.error, "The waiting board did not load"),
      });
    }
  }, [board.error]);

  const title = slug ? `Schedule · ${slug}` : "Schedule";

  if (board.isError) {
    return (
      <div className="schedule-page">
        <PageTopbar title={title} />
        <div className="waiting-state" role="alert">
          <p>{describeError(board.error, "The waiting board did not load")}</p>
          <Button variant="primary" onClick={() => void board.refetch()}>
            Retry
          </Button>
        </div>
      </div>
    );
  }
  if (!board.data) {
    return (
      <div className="schedule-page" aria-busy="true">
        <PageTopbar title={title} />
        <p className="waiting-state">Loading what is waiting…</p>
        <SkeletonGrid />
      </div>
    );
  }

  const data = board.data;
  if (waitingCount(data) === 0) {
    return (
      <div className="schedule-page">
        <PageTopbar title={title} />
        <div className="waiting-state">
          <p>Nothing is waiting. Every open ticket can move without anyone.</p>
          <Link className="btn-secondary" to={pathForPage("work-items")}>
            Open the board
          </Link>
        </div>
      </div>
    );
  }

  const overdue = data.dated.filter((row) => row.wait?.overdue);
  return (
    <div className="schedule-page">
      <PageTopbar title={title} />
      {overdue.length > 0 ? (
        <section className="waiting-overdue" aria-labelledby="waiting-overdue-title">
          <h2 id="waiting-overdue-title">
            Past their wake date <span className="waiting-count">{overdue.length}</span>
          </h2>
          <p className="waiting-empty-note">
            The wake sweep has not woken these yet. Wake them, or move their date.
          </p>
          <ul className="waiting-list">
            {overdue.map((row) => (
              <WaitRow key={row.key} row={row} workspaceSlug={slug} onChanged={onChanged} />
            ))}
          </ul>
        </section>
      ) : null}
      <div className="waiting-columns">
        <WaitingCalendar rows={data.dated} workspaceSlug={slug} onChanged={onChanged} />
        <WaitingGroups groups={data.groups} workspaceSlug={slug} onChanged={onChanged} />
      </div>
    </div>
  );
}
