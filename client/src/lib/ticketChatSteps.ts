import type { ChatMessageView } from "../components/chat/chatUtils";
import type { TimelineVisit } from "./ticketTimeline";
import { parseTimestamp } from "./timestamps";

/**
 * Where each of a ticket's run steps goes in its chat thread.
 *
 * A step sits where it ended: after the last message written before it ended,
 * or ahead of every message when it ended before anyone wrote. A step still
 * running has not ended, so it goes after every message: what is live is
 * always the newest thing in the thread, and it stays there while it streams.
 * A message with no timestamp cannot be placed against, so it never anchors
 * a step; the step goes after the timestamped message before it.
 */
export interface PlacedRunSteps {
  /** Ended before the first message, oldest first. */
  leading: TimelineVisit[];
  /** By message id: the steps that ended after it and before the next, oldest first. */
  after: Map<string, TimelineVisit[]>;
  /** Still running, oldest first. */
  trailing: TimelineVisit[];
}

export function placeRunSteps(
  messages: readonly ChatMessageView[],
  visits: readonly TimelineVisit[],
): PlacedRunSteps {
  const placed: PlacedRunSteps = { leading: [], after: new Map(), trailing: [] };
  const anchors = messages
    .map((message) => ({ id: message.id, at: parseTimestamp(message.created_at ?? null)?.getTime() }))
    .filter((anchor): anchor is { id: string; at: number } => anchor.at !== undefined);
  const ordered = [...visits].sort((a, b) => endTime(a) - endTime(b));
  for (const visit of ordered) {
    if (visit.active || !visit.endedAt) {
      placed.trailing.push(visit);
      continue;
    }
    const ended = visit.endedAt.getTime();
    // The last message at or before the step's end; ties go to the message.
    let anchor: string | null = null;
    for (const candidate of anchors) {
      if (candidate.at <= ended) anchor = candidate.id;
      else break;
    }
    if (anchor === null) placed.leading.push(visit);
    else placed.after.set(anchor, [...(placed.after.get(anchor) ?? []), visit]);
  }
  return placed;
}

/** A running step sorts by when it started, after every ended one at the same time. */
function endTime(visit: TimelineVisit): number {
  const at = visit.endedAt ?? visit.startedAt;
  return at ? at.getTime() : Number.POSITIVE_INFINITY;
}
