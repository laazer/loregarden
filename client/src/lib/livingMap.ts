/**
 * The living map's rules, kept out of React so they can be tested alone.
 *
 * The vine is the conversation's order: items are drawn by `seq`, one fixed-
 * height row each, so a row's place is its index and nothing is measured. A
 * lens hides what does not answer its question; within a lens the order, and
 * so every row's place, still comes from `seq` alone (append-stable, as
 * living-map's layout is: `harshit-pi/living-map` at 81df5a7).
 */

import type { MapItem, MapScope } from "../api/livingMapApi";
import type { VineMark } from "./vine";

export type MapLens = "all" | "waiting" | "open" | "decided" | "changed" | "sent";

export const LENSES: { key: MapLens; label: string; question: string }[] = [
  { key: "all", label: "All", question: "Everything on this map, in the order it happened" },
  { key: "waiting", label: "Waiting", question: "What waits on you" },
  { key: "open", label: "Open", question: "What is still open" },
  { key: "decided", label: "Decided", question: "What was answered, decided or done" },
  { key: "changed", label: "Changed", question: "What the runs did" },
  { key: "sent", label: "Sent", question: "The cards this chat sent: tickets, plans, boards and diffs" },
];

/**
 * The lenses a map offers. Only a chat sends cards, so a ticket's map has no
 * Sent lens: it could only ever say nothing.
 */
export function lensesFor(scope: MapScope): typeof LENSES {
  return scope === "chat" ? LENSES : LENSES.filter((lens) => lens.key !== "sent");
}

export function inLens(item: MapItem, lens: MapLens): boolean {
  switch (lens) {
    case "all":
      return true;
    case "waiting":
      return item.state === "waiting";
    case "open":
      return item.state === "open" && item.kind !== "topic" && item.kind !== "change";
    case "decided":
      return item.state === "settled" && item.kind !== "topic" && item.kind !== "change";
    case "changed":
      return item.kind === "change";
    case "sent":
      return item.card_keys.length > 0;
  }
}

/**
 * How many each lens holds. Sent counts the cards, not the rows: a ticket card
 * relayed three times is one row and three cards, as the thread shows three.
 */
export function lensCounts(items: readonly MapItem[]): Record<MapLens, number> {
  const counts = { all: items.length, waiting: 0, open: 0, decided: 0, changed: 0, sent: 0 };
  const sent = new Set<string>();
  for (const item of items) {
    for (const { key } of LENSES) {
      if (key !== "all" && key !== "sent" && inLens(item, key)) counts[key] += 1;
    }
    for (const key of item.card_keys) sent.add(key);
  }
  counts.sent = sent.size;
  return counts;
}

/** The small mark beside a row's state mark naming the kind of card it carries. */
export type CardMark = "ticket" | "plan" | "board" | "diff" | "card";

const CARD_MARKS: Record<string, CardMark> = {
  ticket: "ticket",
  ticket_workflow: "ticket",
  ticket_criteria: "ticket",
  ticket_done: "ticket",
  parent_ticket: "ticket",
  ticket_list: "ticket",
  todo_list: "plan",
  kanban: "board",
  filterable_kanban: "board",
  status_column: "board",
  edit: "diff",
  commit: "diff",
  research_diff: "diff",
};

/** A row carrying a card gets its kind's mark; a row carrying none gets none. */
export function cardMark(item: MapItem): CardMark | null {
  if (!item.card_keys.length || !item.card_kind) return null;
  return CARD_MARKS[item.card_kind] ?? "card";
}

/** A topic is a fork in the vine; every other item grows the mark its state says. */
export function itemMark(item: MapItem): VineMark {
  if (item.kind === "topic") return "fork";
  switch (item.state) {
    case "settled":
      return "leaf";
    case "waiting":
      return "bud-held";
    case "failed":
      return "bud-blocked";
    case "dropped":
      return "pruned";
    case "open":
      return "bud-open";
  }
}

/**
 * Every row is this tall, so a row's top is its index times this: room for a
 * title on two lines and the topic and age under it, so a question can be
 * read where it sits rather than only in a tooltip.
 */
export const MAP_ROW_PX = 56;

/**
 * A topic's tendril: from the topic's row down the right-hand gutter, with a
 * curl into each row that hangs off it. Rows are given by their index in the
 * drawn list, so the path follows from the data alone; a topic whose rows are
 * all hidden by the lens draws nothing.
 */
export function tendrilPath(topicRow: number, memberRows: readonly number[], gutter: number): string {
  if (memberRows.length === 0) return "";
  const y = (row: number) => row * MAP_ROW_PX + MAP_ROW_PX / 2;
  const last = Math.max(...memberRows);
  const spine = `M 0 ${y(topicRow)} C ${gutter} ${y(topicRow)}, ${gutter} ${y(topicRow)}, ${gutter} ${y(topicRow) + MAP_ROW_PX / 2} V ${y(last) - MAP_ROW_PX / 2}`;
  const curls = memberRows
    .map((row) => `M ${gutter} ${y(row) - MAP_ROW_PX / 2} C ${gutter} ${y(row)}, ${gutter} ${y(row)}, 0 ${y(row)}`)
    .join(" ");
  return `${spine} ${curls}`;
}

/**
 * One drawn row: an item, or a run of identical runs folded into one.
 *
 * A ticket's runs repeat: the same agent on the same stage, settling the same
 * way, a dozen times over a rework loop. Consecutive repeats fold into the
 * first one's row with a count, so the row stays where the first one was and
 * a later repeat raises the count rather than adding a row (still
 * append-stable). A repeat that ended differently (one failed among
 * successes) is not folded: that difference is the news.
 */
export interface MapRow {
  item: MapItem;
  /** Every item the row stands for, oldest first; one for an unfolded row. */
  members: MapItem[];
}

const foldsInto = (row: MapRow, item: MapItem) =>
  item.kind === "change" &&
  row.item.kind === "change" &&
  item.title === row.item.title &&
  item.state === row.item.state &&
  item.topic_id === row.item.topic_id;

export function foldRuns(items: readonly MapItem[]): MapRow[] {
  const rows: MapRow[] = [];
  for (const item of items) {
    const last = rows.at(-1);
    if (last && foldsInto(last, item)) last.members.push(item);
    else rows.push({ item, members: [item] });
  }
  return rows;
}

/**
 * The topic a row's chip should name, or null when the chip would only repeat
 * the topic heading the row already sits under (the nearest topic row above
 * it). The chip earns its place where an item's topic is not the one it is
 * drawn beneath: interleaved stages, or a lens that hid the heading.
 */
export function chipTopicId(rows: readonly MapRow[], index: number): string | null {
  const topicId = rows[index].item.topic_id;
  if (!topicId) return null;
  for (let above = index - 1; above >= 0; above -= 1) {
    const row = rows[above].item;
    if (row.kind === "topic") return row.id === topicId ? null : topicId;
  }
  return topicId;
}
