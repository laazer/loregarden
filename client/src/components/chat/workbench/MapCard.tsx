import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { livingMapApi, type MapItem, type MapItemKind } from "../../../api/livingMapApi";
import { MAP_SECTIONS, mapSections, type MapSectionKey, type SectionRow } from "../../../lib/livingMapSections";
import { formatRelativeAge } from "../../../lib/timestamps";
import { describeError } from "../../../state/toastStore";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { PaneSkeleton } from "../../ui/PaneSkeleton";
import { primitiveKindLabel } from "../primitiveHistory";
import { WorkbenchCard } from "./WorkbenchCard";
import "./MapCard.css";

/** Past this many items a filter sits above the sections. */
const FILTER_THRESHOLD = 50;

const EMPTY_TEXT =
  "Start the conversation, and what waits on you, its plans and topics, and the tickets, boards and diffs Baxter sends are mapped here as they happen. Open the gallery to see every kind of card.";

const KIND_LABEL: Record<MapItemKind, string> = {
  topic: "Topic",
  question: "Question",
  task: "Step",
  wait: "Waiting on you",
  assumption: "Assumption",
  change: "Run",
  card: "Card",
};

const STATE_LABEL: Record<MapItem["state"], string> = {
  open: "Open",
  waiting: "Waits on you",
  settled: "Settled",
  dropped: "Dropped",
  failed: "Failed",
};

/** A plan's step is a step, not a plan; every other row is named by the card it came from. */
function kindLabel(item: MapItem): string {
  if (item.kind === "task" || !item.card_kind) return KIND_LABEL[item.kind];
  return primitiveKindLabel(item.card_kind);
}

/** A card that names nothing is filed under its kind ("pr cycle"): name it once, by its label. */
function rowLabel(item: MapItem): string {
  return item.card_kind && item.title === item.card_kind.replace(/_/g, " ") ? kindLabel(item) : item.title;
}

const jumpLabel = (item: MapItem) => (item.state === "waiting" ? "Answer in thread" : "Show in thread");

/**
 * The workbench's Map: everything the thread holds, each item once, in four
 * sections: what waits on you, what is still open, what was settled, and the
 * cards Baxter sent. Only "Waits on you" is open on arrival.
 *
 * One source: the chat's living map, which files every card the thread sent
 * (a card with no state of its own as kind `card`), so nothing is listed twice
 * or missed between a server half and a browser half.
 */
export function MapCard({
  sessionId,
  onShowInThread,
  onOpenGallery,
}: {
  /** The open chat; "" before it has one. */
  sessionId: string;
  onShowInThread: (messageId: string) => void;
  onOpenGallery: () => void;
}) {
  const map = useQuery({
    queryKey: ["living-map", "chat", sessionId],
    queryFn: () => livingMapApi.refresh("chat", sessionId),
    enabled: Boolean(sessionId),
    refetchInterval: 15_000,
  });
  const items = useMemo(() => map.data?.items ?? [], [map.data]);
  const waiting = items.filter((item) => item.state === "waiting" && item.kind !== "card").length;

  let body;
  if (!sessionId) body = <p className="chat-map-empty">{EMPTY_TEXT}</p>;
  else if (map.isLoading) body = <PaneSkeleton variant="list" rows={4} label="Reading this map…" />;
  else
    body = (
      <>
        {map.error ? (
          <div className="chat-map-failed" role="alert">
            <p>{describeError(map.error, "Couldn't load this map")}</p>
            <Button variant="secondary" compact disabled={map.isFetching} onClick={() => void map.refetch()}>
              {map.isFetching ? "Trying…" : "Try again"}
            </Button>
          </div>
        ) : null}
        {items.length ? (
          <MapSections items={items} onShowInThread={onShowInThread} />
        ) : map.data ? (
          <p className="chat-map-empty">{EMPTY_TEXT}</p>
        ) : null}
        {map.data?.sources.some((source) => !source.ok) ? (
          <ul className="chat-map-problems" role="status">
            {/* ux-ok: shown only when a source failed; the sections above have their own empty states. */}
            {map.data.sources
              .filter((source) => !source.ok)
              .map((source) => (
                <li key={source.name}>{source.error}</li>
              ))}
          </ul>
        ) : null}
      </>
    );

  return (
    <WorkbenchCard
      title="Map"
      meta={waiting ? `${waiting} wait${waiting === 1 ? "s" : ""} on you` : undefined}
      action={
        <Button variant="plain" className="chat-side-card-link" onClick={onOpenGallery}>
          Gallery
        </Button>
      }
    >
      {body}
    </WorkbenchCard>
  );
}

function MapSections({
  items,
  onShowInThread,
}: {
  items: readonly MapItem[];
  onShowInThread: (messageId: string) => void;
}) {
  const [open, setOpen] = useState<ReadonlySet<MapSectionKey>>(
    () => new Set(MAP_SECTIONS.filter((section) => section.openByDefault).map((section) => section.key)),
  );
  const [filter, setFilter] = useState("");
  const [topicId, setTopicId] = useState<string | null>(null);
  const [detailsId, setDetailsId] = useState<string | null>(null);
  const baseId = useId();
  const detailButtons = useRef(new Map<string, HTMLButtonElement>());

  const needle = filter.trim().toLowerCase();
  const shown = needle ? items.filter((item) => item.title.toLowerCase().includes(needle)) : items;
  const sections = useMemo(() => mapSections(shown), [shown]);
  const topics = useMemo(() => new Map(items.filter((i) => i.kind === "topic").map((i) => [i.id, i])), [items]);

  const closeDetails = () => {
    if (!detailsId) return;
    detailButtons.current.get(detailsId)?.focus();
    setDetailsId(null);
  };
  // Escape closes the open details and hands focus back to the toggle that opened them.
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Escape" || !detailsId) return;
    event.stopPropagation();
    closeDetails();
  };
  const toggleSection = (key: MapSectionKey) => {
    const next = new Set(open);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    setOpen(next);
  };

  const row = ({ item, members }: SectionRow) => {
    const topic = item.topic_id ? topics.get(item.topic_id) : undefined;
    const dim = topicId !== null && item.id !== topicId && item.topic_id !== topicId;
    const showing = item.id === detailsId;
    const detailId = `${baseId}-detail-${item.id}`;
    const toggleDetails = () => setDetailsId(showing ? null : item.id);
    const messageId = item.message_id;
    return (
      <li key={item.id} className={`chat-map-row is-${item.state}${dim ? " is-dim" : ""}`}>
        <div className="chat-map-row-main">
          <Button
            variant="plain"
            className="chat-map-name"
            title={messageId ? jumpLabel(item) : "Details"}
            onClick={() => (messageId ? onShowInThread(messageId) : toggleDetails())}
          >
            {rowLabel(item) === kindLabel(item) ? null : <span className="chat-map-kind">{kindLabel(item)}</span>}
            <span className="chat-map-label">{rowLabel(item)}</span>
          </Button>
          <Button
            ref={(node: HTMLButtonElement | null) => {
              if (node) detailButtons.current.set(item.id, node);
              else detailButtons.current.delete(item.id);
            }}
            variant="plain"
            className="chat-map-more"
            aria-expanded={showing}
            aria-controls={showing ? detailId : undefined}
            aria-label={`Details: ${rowLabel(item)}`}
            title="Details"
            onClick={toggleDetails}
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
              <path d="m6 9 6 6 6-6" />
            </svg>
          </Button>
        </div>
        <div className="chat-map-meta">
          {members.length > 1 ? (
            <span className="chat-map-times" title={`Sent ${members.length} times in a row`}>
              ×{members.length}
            </span>
          ) : null}
          {topic && topic.id !== item.id ? (
            <Button
              variant="plain"
              className={`chat-map-topic${topic.id === topicId ? " is-on" : ""}`}
              aria-pressed={topic.id === topicId}
              title={`Show what hangs off ${topic.title}`}
              onClick={() => setTopicId(topic.id === topicId ? null : topic.id)}
            >
              {topic.title}
            </Button>
          ) : null}
          <span className="chat-map-age">{formatRelativeAge(item.happened_at)}</span>
        </div>
        {showing ? (
          <div id={detailId} className="chat-map-detail" role="region" aria-label={`Details: ${rowLabel(item)}`}>
            <dl>
              <dt>What</dt>
              <dd>
                {kindLabel(item)} · {STATE_LABEL[item.state]}
                {members.length > 1 ? ` · ${members.length} times` : ""}
              </dd>
              <dt>When</dt>
              <dd>
                {members.length > 1
                  ? `${new Date(members.at(-1)!.happened_at).toLocaleString()} to ${new Date(item.happened_at).toLocaleString()}`
                  : new Date(item.happened_at).toLocaleString()}
              </dd>
              {topic && topic.id !== item.id ? (
                <>
                  <dt>Topic</dt>
                  <dd>{topic.title}</dd>
                </>
              ) : null}
            </dl>
            {item.detail && item.detail !== item.title ? <p className="chat-map-detail-text">{item.detail}</p> : null}
            <div className="chat-map-detail-actions">
              {messageId ? (
                <Button variant="secondary" compact onClick={() => onShowInThread(messageId)}>
                  {jumpLabel(item)}
                </Button>
              ) : null}
              <Button variant="plain" className="chat-map-detail-close" onClick={closeDetails}>
                Close
              </Button>
            </div>
          </div>
        ) : null}
      </li>
    );
  };

  return (
    <div className="chat-map" onKeyDown={onKeyDown}>
      {items.length > FILTER_THRESHOLD ? (
        <Input
          className="chat-map-filter"
          aria-label="Filter the map"
          placeholder="Filter by words"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
      ) : null}
      {/* ux-ok: MAP_SECTIONS is a fixed list of four, never fetched; each section handles its own empty case. */}
      {MAP_SECTIONS.map((section) => {
        const rows = sections[section.key];
        const count = rows.reduce((sum, r) => sum + r.members.length, 0);
        // A filter shows what it matched wherever it is, folded or not.
        const expanded = open.has(section.key) || Boolean(needle);
        const headId = `${baseId}-${section.key}-head`;
        const bodyId = `${baseId}-${section.key}-body`;
        return (
          <section key={section.key} className={`chat-map-section is-${section.key}`} aria-labelledby={headId}>
            <h4 className="chat-map-section-head">
              <Button
                id={headId}
                variant="plain"
                className="chat-map-section-toggle"
                aria-expanded={expanded}
                aria-controls={bodyId}
                onClick={() => toggleSection(section.key)}
              >
                <svg className="chat-map-chevron" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
                  <path d="m6 9 6 6 6-6" />
                </svg>
                <span>{section.label}</span>
                <span className="chat-map-count">{count}</span>
              </Button>
            </h4>
            {expanded ? (
              rows.length ? (
                <ol id={bodyId} className="chat-map-rows" aria-label={`${section.label}: ${count}`}>
                  {rows.map(row)}
                </ol>
              ) : (
                <p id={bodyId} className="chat-map-empty">
                  {needle ? `Nothing here matches “${filter.trim()}”.` : section.empty}
                </p>
              )
            ) : null}
          </section>
        );
      })}
    </div>
  );
}
