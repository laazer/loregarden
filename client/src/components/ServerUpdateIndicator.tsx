import { useQuery } from "@tanstack/react-query";
import { useCallback, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";

import type { ServerUpdate, ServerUpdatePhase, WaitingOn } from "../api/versionApi";
import { versionApi } from "../api/versionApi";
import { useAnchoredPanelPosition } from "../hooks/useAnchoredPanelPosition";
import { useDismissOnOutside } from "../hooks/useDismissOnOutside";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { ticketPath } from "../lib/appNavigation";
import { formatClockTime } from "../lib/timestamps";
import { Button } from "./ui/Button";
import "./ServerUpdateIndicator.css";

/** A restart is asked for only seconds before the server goes, so a slower poll misses it. */
const REFRESH_MS = 5_000;
/** Past this the list is a count: it says what the update waits for, not everything running. */
const NAMED = 5;

interface Copy {
  label: string;
  title: string;
  body: string;
}

const COPY: Record<Exclude<ServerUpdatePhase, "none">, Copy> = {
  waiting: {
    label: "Update waiting",
    title: "An update is waiting to restart the server",
    body: "Nothing is paused. Tickets keep starting and running, and the server restarts as soon as that would cut no work short.",
  },
  paused: {
    label: "New work paused",
    title: "New work is paused for an update",
    body: "The server is about to restart onto a merged change. Until it has, no ticket starts its next stage. Queued tickets keep their place and start by themselves afterwards.",
  },
  restarting: {
    label: "Restarting",
    title: "The server is restarting",
    body: "It is usually back in about a minute, and pages may not load until then. Queued tickets start by themselves afterwards.",
  },
};

function Times({ update }: { update: ServerUpdate }) {
  const since = formatClockTime(update.waiting_since);
  const pauses = formatClockTime(update.pauses_at);
  const restarts = formatClockTime(update.restarts_by);
  if (update.phase === "restarting" || !(since || pauses || restarts)) return null;
  return (
    <dl className="server-update-times">
      {since ? (
        <>
          <dt>Waiting since</dt>
          <dd>{since}</dd>
        </>
      ) : null}
      {pauses ? (
        <>
          <dt>New work pauses</dt>
          <dd>about {pauses}, if it is still waiting</dd>
        </>
      ) : null}
      {restarts ? (
        <>
          <dt>Restarts</dt>
          <dd>by about {restarts}, even if work is still running</dd>
        </>
      ) : null}
    </dl>
  );
}

function WaitingFor({ items, onOpen }: { items: WaitingOn[]; onOpen: () => void }) {
  const headingId = useId();
  if (items.length === 0) return null;
  const more = items.length - NAMED;
  return (
    <section aria-labelledby={headingId}>
      <h3 id={headingId} className="server-update-heading">
        Waiting for
      </h3>
      <ul className="server-update-list">
        {items.slice(0, NAMED).map((item) => (
          <li key={item.ticket_id || "chat"}>
            {item.ticket_id ? (
              <>
                <Link to={ticketPath(item.ticket_id)} onClick={onOpen}>
                  {item.external_id}
                </Link>{" "}
                <span className="server-update-doing">{item.doing}</span>
              </>
            ) : (
              item.doing
            )}
          </li>
        ))}
        {more > 0 ? <li className="server-update-doing">and {more} more</li> : null}
      </ul>
    </section>
  );
}

function PhaseIcon({ phase }: { phase: ServerUpdatePhase }) {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
      {phase === "paused" ? (
        <path d="M9 5v14M15 5v14" />
      ) : (
        <path d="M20 12a8 8 0 1 1-2.3-5.7M20 3v4h-4" strokeLinejoin="round" />
      )}
    </svg>
  );
}

/**
 * Topbar: "why is nothing starting?", when the answer is that the server is
 * about to restart onto a merged change. Absent the rest of the time.
 *
 * Quiet while an update only waits, since tickets still start; amber once new
 * work is held. The popup says what it waits for, linked, and by when it ends.
 */
export function ServerUpdateIndicator() {
  const [open, setOpen] = useState(false);
  const titleId = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const query = useQuery({
    queryKey: ["server-update"],
    queryFn: versionApi.update,
    refetchInterval: REFRESH_MS,
    meta: { errorTitle: "Load update status" },
  });
  const failure = usePolledReadFailure(query, "server-update", query.data !== undefined);
  const phase = query.data?.phase ?? "none";
  const shown = open && phase !== "none";
  // Otherwise the next update, hours later, would open the popup by itself.
  if (open && query.data && phase === "none") setOpen(false);
  const panelStyle = useAnchoredPanelPosition(shown, triggerRef, panelRef, { align: "right" });
  const close = useCallback(() => {
    // Only from inside the popup: a click elsewhere has already moved focus.
    if (panelRef.current?.contains(document.activeElement)) triggerRef.current?.focus();
    setOpen(false);
  }, []);
  useDismissOnOutside(shown, rootRef, close);

  const copy = phase === "none" ? null : COPY[phase];
  return (
    <div className="server-update" ref={rootRef}>
      {/* Always mounted: a live region added with its text is not announced. */}
      <span role="status" className="server-update-announcement">
        {phase === "none" || phase === "waiting" ? "" : copy?.title}
      </span>
      {query.data && copy ? (
        <Button
          ref={triggerRef}
          variant="secondary"
          className={`topbar-action-btn topbar-action-btn--phone-icon server-update-trigger--${phase}`}
          aria-label={`${copy.label}: about this update`}
          aria-haspopup="dialog"
          aria-expanded={shown}
          onClick={() => setOpen((value) => !value)}
        >
          <PhaseIcon phase={phase} />
          <span className="topbar-action-label">{copy.label}</span>
        </Button>
      ) : null}
      {query.data && copy && shown ? (
        <div
          ref={panelRef}
          role="dialog"
          aria-labelledby={titleId}
          className="server-update-panel"
          style={panelStyle ?? { position: "fixed", visibility: "hidden" }}
        >
          <h2 id={titleId} className="server-update-title">
            {copy.title}
          </h2>
          <p className="server-update-body">{copy.body}</p>
          <Times update={query.data} />
          {phase === "restarting" ? null : (
            <WaitingFor items={query.data.waiting_on} onOpen={() => setOpen(false)} />
          )}
          {query.data.error ? (
            <p className="server-update-doing">What it is waiting for could not be read: {query.data.error}</p>
          ) : null}
          {failure.stale ? (
            <p className="server-update-doing">The server is not answering, so this may be out of date.</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
