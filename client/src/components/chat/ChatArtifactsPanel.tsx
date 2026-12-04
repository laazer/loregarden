import { useId, useState } from "react";
import { Link } from "react-router-dom";

import type { TicketVisuals } from "../../api/reviewApi";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { ticketPath } from "../../lib/appNavigation";
import { formatLocalTimestamp, formatRelativeAge } from "../../lib/timestamps";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { ChatArtifactsList } from "./ChatArtifactsList";
import { isVisualItem, type ChatArtifactItem } from "./chatVisuals";
import { ReviewShotsPrimitive } from "./primitives/ReviewShotsPrimitive";
import type { ThreadPrimitiveSubmit } from "./primitives/types";

type Filter = "all" | "visuals";

/** The ticket's visuals read, as the dock holds it (`useQuery`'s fields this panel reads). */
export interface TicketVisualsRead {
  data: TicketVisuals | undefined;
  isPending: boolean;
  isError: boolean;
  isFetching: boolean;
  error: unknown;
  refetch: () => unknown;
}

const FALLBACK = "Could not load the screenshots this ticket's stages attached.";

/**
 * "Where is that picture?" — the chat's cards and the operator's images, and on
 * a ticket every screenshot its stages attached as evidence, which no chat
 * turn may ever have shown. "Visuals" narrows both halves to pictures.
 */
export function ChatArtifactsPanel({
  items,
  ticketId,
  visuals,
  onShowInChat,
  onSubmit,
}: {
  items: readonly ChatArtifactItem[];
  /** The ticket this thread is about, or null off a ticket. */
  ticketId: string | null;
  visuals: TicketVisualsRead;
  onShowInChat: (messageId: string) => void;
  onSubmit: ThreadPrimitiveSubmit;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const chatHeading = useId();
  const ticketHeading = useId();
  const evidence = visuals.data?.items ?? [];
  const chatVisuals = items.filter(isVisualItem);
  const shown = filter === "visuals" ? chatVisuals : items;
  const visualCount = chatVisuals.length + evidence.reduce((sum, item) => sum + item.screenshots.length, 0);
  const onTicket = ticketId !== null;

  return (
    <div className="chat-artifacts-panel">
      <div className="chat-artifacts-filter" role="group" aria-label="Which artifacts to show">
        <Button
          variant="plain"
          className={`chat-artifacts-filter-option${filter === "all" ? " is-on" : ""}`}
          aria-pressed={filter === "all"}
          onClick={() => setFilter("all")}
        >
          All
        </Button>
        <Button
          variant="plain"
          className={`chat-artifacts-filter-option${filter === "visuals" ? " is-on" : ""}`}
          aria-pressed={filter === "visuals"}
          onClick={() => setFilter("visuals")}
        >
          Visuals <span className="chat-artifacts-filter-count">{visualCount}</span>
        </Button>
      </div>
      <section aria-labelledby={onTicket ? chatHeading : undefined} aria-label={onTicket ? undefined : "In this chat"}>
        {onTicket ? (
          <h3 id={chatHeading} className="chat-artifacts-heading">
            In this chat
          </h3>
        ) : null}
        <ChatArtifactsList
          items={shown}
          emptyText={
            filter === "visuals"
              ? "No pictures in this chat yet. Screenshots Baxter shows and images you attach collect here."
              : "Nothing made yet. Tickets, plans, questions, diffs and screenshots Baxter creates in this chat, and images you attach, collect here, newest first."
          }
          onShowInChat={onShowInChat}
          onSubmit={onSubmit}
        />
      </section>
      {ticketId !== null ? (
        <section aria-labelledby={ticketHeading}>
          <h3 id={ticketHeading} className="chat-artifacts-heading">
            Attached by this ticket&rsquo;s stages
          </h3>
          <TicketEvidence ticketId={ticketId} visuals={visuals} />
        </section>
      ) : null}
    </div>
  );
}

function TicketEvidence({ ticketId, visuals }: { ticketId: string; visuals: TicketVisualsRead }) {
  const data = visuals.data;
  const failure = usePolledReadFailure(visuals, ticketId, (data?.items.length ?? 0) > 0);
  if (failure.blocking) {
    return (
      <div className="chat-artifacts-note" role="alert">
        <p>{describeError(failure.blocking.error, FALLBACK)}</p>
        <Button variant="plain" className="chat-artifact-show" disabled={visuals.isFetching} onClick={() => void visuals.refetch()}>
          Try again
        </Button>
      </div>
    );
  }
  if (visuals.isPending || !data) {
    return (
      <p className="chat-artifacts-note" role="status">
        Loading this ticket&rsquo;s screenshots…
      </p>
    );
  }
  return (
    <>
      {failure.stale ? (
        <StaleReadNotice
          lead="These screenshots may be out of date —"
          error={failure.stale.error}
          fallback={FALLBACK}
        />
      ) : null}
      {data.unreadable.length > 0 ? (
        <p className="chat-artifacts-note" role="status">
          {data.unreadable.length === 1
            ? "One evidence record's screenshots could not be read."
            : `${data.unreadable.length} evidence records' screenshots could not be read.`}{" "}
          <Link to={ticketPath(ticketId, "outputs")}>Open the ticket&rsquo;s outputs</Link> to see them raw.
        </p>
      ) : null}
      {data.items.length === 0 ? (
        <p className="chat-artifacts-empty">
          No stage has attached screenshots to this ticket yet. Visual review and real-surface checks put theirs
          here.
        </p>
      ) : (
        <ol className="chat-artifacts" aria-label={`${data.items.length} screenshot sets from this ticket's stages`}>
          {data.items.map((item) => (
            <li key={item.artifact_id} className="chat-artifact">
              <div className="chat-artifact-head">
                <span className="chat-artifact-kind">Screenshots</span>
                <span className="chat-artifact-label" title={formatLocalTimestamp(item.created_at)}>
                  {formatRelativeAge(item.created_at)}
                </span>
              </div>
              <ReviewShotsPrimitive
                part={{
                  primitive: "review_shots",
                  ticket_id: data.ticket_id,
                  shots: item.screenshots,
                  title: item.title || null,
                }}
              />
            </li>
          ))}
        </ol>
      )}
    </>
  );
}
