/**
 * A chat's living map as the workbench lists it: four sections, each item in
 * exactly one.
 *
 * The map is the one source. Every card a turn sent is on it (the server files
 * a card with no state of its own as kind `card`), so a question card is its
 * questions, in their state, and never also listed as something sent.
 */

import type { MapItem } from "../api/livingMapApi";

export type MapSectionKey = "waiting" | "open" | "settled" | "sent";

export const MAP_SECTIONS: {
  key: MapSectionKey;
  label: string;
  /** What the section shows when it holds nothing. */
  empty: string;
  /** Only what waits on the operator is open on arrival. */
  openByDefault: boolean;
}[] = [
  { key: "waiting", label: "Waits on you", empty: "Nothing waits on you.", openByDefault: true },
  { key: "open", label: "Open", empty: "No plan or topic is still in play.", openByDefault: false },
  { key: "settled", label: "Settled", empty: "Nothing answered or resolved yet.", openByDefault: false },
  {
    key: "sent",
    label: "Sent",
    empty: "Tickets, plans, boards and diffs Baxter sends collect here, newest first.",
    openByDefault: false,
  },
];

export function mapSection(item: MapItem): MapSectionKey {
  if (item.kind === "card") return "sent";
  if (item.state === "waiting") return "waiting";
  if (item.state === "open") return "open";
  return "settled";
}

/** One drawn row: an item, or a run of the same card sent again and again. */
export interface SectionRow {
  /** The newest member: the row shows and jumps to it. */
  item: MapItem;
  /** Every item the row stands for. */
  members: MapItem[];
}

const newestFirst = (a: MapItem, b: MapItem) =>
  b.happened_at.localeCompare(a.happened_at) || b.seq - a.seq;

/**
 * A run of the same card in a row (a PR cycle reported on every push) folds
 * into one row with a count, the way a ticket map folds repeated runs: a
 * hundred rows that all say "PR cycle" is a wall, not a list.
 */
function foldRepeats(items: readonly MapItem[]): SectionRow[] {
  const rows: SectionRow[] = [];
  for (const item of items) {
    const last = rows.at(-1);
    if (last && last.item.card_kind === item.card_kind && last.item.title === item.title) {
      last.members.push(item);
    } else {
      rows.push({ item, members: [item] });
    }
  }
  return rows;
}

/**
 * The map's items by section. The state sections keep the map's order (the
 * order things happened); Sent is newest first, as the thread's card index was.
 * Topics are listed like any other item: a ticket or plan still in play is
 * what Open is for.
 */
export function mapSections(items: readonly MapItem[]): Record<MapSectionKey, SectionRow[]> {
  const sorted: Record<MapSectionKey, MapItem[]> = { waiting: [], open: [], settled: [], sent: [] };
  for (const item of [...items].sort((a, b) => a.seq - b.seq)) sorted[mapSection(item)].push(item);
  return {
    waiting: sorted.waiting.map((item) => ({ item, members: [item] })),
    open: sorted.open.map((item) => ({ item, members: [item] })),
    settled: sorted.settled.map((item) => ({ item, members: [item] })),
    sent: foldRepeats(sorted.sent.sort(newestFirst)),
  };
}
