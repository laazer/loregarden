/**
 * Where each line of a ticket's transition history sits on its timeline.
 *
 * The timeline (`ticketTimeline.ts`) is the stage visits; the history is what
 * the control plane decided around them: gates, holds, requeues, repairs, state
 * moves. A line belongs INSIDE a visit when it is about that visit, and BETWEEN
 * visits when it is about the ticket.
 *
 * Inside, by the rule outputs already use for a line that names a stage: the
 * latest visit of that stage begun by then. Plus one check, because a history
 * line can be about the NEXT pass of a stage rather than the last one: a
 * requeue of `spec` sent while `implement` runs is not part of `spec` #1. So the
 * line stays inside only while that visit is the latest one begun, or within
 * GATE_GRACE_MS of its end, the slack a gate needs to evaluate the finished
 * stage. Measured on lg-carry-product-896: all 77 stage-tagged lines land
 * inside or just after their visit, gates within about 45s of its end.
 *
 * Between, by time: everything else, the state moves above all. A stage start
 * or completion is the visit itself, so it is not said twice.
 */

import type { HistoryLine } from "../utils/ticketHistory";
import type { TimelineVisit } from "./ticketTimeline";
import { parseTimestamp } from "./timestamps";

/** How long after a visit ends a line about it still belongs to it. */
export const GATE_GRACE_MS = 2 * 60 * 1000;

/** Lines the visit list already says, as a visit's start and end. */
const SAID_BY_THE_VISIT = new Set(["StageStarted", "StageCompleted"]);

export type TimelineEntry =
  | { kind: "visit"; visit: TimelineVisit; lines: HistoryLine[] }
  | { kind: "between"; key: string; lines: HistoryLine[] };

function lineTime(line: HistoryLine): number {
  return parseTimestamp(line.at)?.getTime() ?? Number.NEGATIVE_INFINITY;
}

const startOf = (visit: TimelineVisit): number => visit.startedAt?.getTime() ?? Number.POSITIVE_INFINITY;

/** The visit a line is about, or -1 when it is about the ticket. `visits` oldest first. */
export function visitForLine(visits: readonly TimelineVisit[], line: HistoryLine): number {
  if (!line.stageKey) return -1;
  const at = lineTime(line);
  let found = -1;
  visits.forEach((visit, index) => {
    if (visit.visit.stage_key !== line.stageKey || startOf(visit) > at) return;
    if (found === -1 || startOf(visit) >= startOf(visits[found])) found = index;
  });
  if (found === -1) return -1;
  const candidate = visits[found];
  const overtaken = visits.some((other) => other !== candidate && startOf(other) > startOf(candidate) && startOf(other) <= at);
  if (!overtaken) return found;
  const end = candidate.endedAt?.getTime();
  return end !== undefined && at <= end + GATE_GRACE_MS ? found : -1;
}

/**
 * Visits and history as one list, newest first: each visit with its own lines
 * (oldest first, as the visit's body reads), and the lines between visits
 * grouped where they fell. `visits` is oldest first, as `buildTicketTimeline`
 * returns them.
 */
export function weaveHistory(visits: readonly TimelineVisit[], lines: readonly HistoryLine[]): TimelineEntry[] {
  const stagesWithVisits = new Set(visits.map((visit) => visit.visit.stage_key));
  const inside: HistoryLine[][] = visits.map(() => []);
  // betweenAfter[i]: lines after the i-th visit began and before the next; [0] is before any.
  const betweenAfter: HistoryLine[][] = Array.from({ length: visits.length + 1 }, () => []);
  const starts = visits.map(startOf);

  for (const line of [...lines].sort((a, b) => lineTime(a) - lineTime(b))) {
    if (SAID_BY_THE_VISIT.has(line.type) && line.stageKey && stagesWithVisits.has(line.stageKey)) continue;
    const index = visitForLine(visits, line);
    if (index !== -1) {
      inside[index].push(line);
      continue;
    }
    const at = lineTime(line);
    betweenAfter[starts.filter((start) => start <= at).length].push(line);
  }

  const entries: TimelineEntry[] = [];
  for (let slot = visits.length; slot >= 0; slot -= 1) {
    const between = betweenAfter[slot];
    if (between.length > 0) {
      entries.push({ kind: "between", key: `between-${between[0].id}`, lines: [...between].reverse() });
    }
    if (slot > 0) entries.push({ kind: "visit", visit: visits[slot - 1], lines: inside[slot - 1] });
  }
  return entries;
}
