import { request } from "./http";

/** Whose map: a Baxter chat or a ticket (`MapScope` on the server). */
export type MapScope = "chat" | "ticket";

/** `MapItemKind` on the server. A `card` is one a chat turn sent that has no state of its own. */
export type MapItemKind = "topic" | "question" | "task" | "wait" | "assumption" | "change" | "card";

/** `MapItemState` on the server. */
export type MapItemState = "open" | "waiting" | "settled" | "dropped" | "failed";

export interface MapItem {
  id: string;
  /** Place on the vine: handed out on append, never changed. */
  seq: number;
  kind: MapItemKind;
  state: MapItemState;
  source: "record";
  title: string;
  detail: string;
  /** The topic item this one hangs off. */
  topic_id: string | null;
  happened_at: string;
  /** The chat message holding the card this came from; null on a ticket's map. */
  message_id: string | null;
  /** That card's `primitive` (`qa`, `todo_list`, `kanban`…); null on a ticket's map. */
  card_kind: string | null;
  /**
   * The cards a chat turn sent that this row is the row for, one key per card
   * (a ticket card relayed twice is one topic with two); empty when the row
   * carries no card, and always on a ticket's map.
   */
  card_keys: string[];
}

/** One source the map was filed from: how many it gave, or why it gave none. */
export interface MapSource {
  name: string;
  count: number;
  ok: boolean;
  error: string;
}

export interface LivingMap {
  scope: MapScope;
  scope_id: string;
  title: string;
  /** In vine order. */
  items: MapItem[];
  sources: MapSource[];
}

export const livingMapApi = {
  /** Files what the records say now (a write) and returns the map. */
  refresh: (scope: MapScope, ref: string) =>
    request<LivingMap>(`/api/living-map/${scope}/${encodeURIComponent(ref)}`, {
      method: "POST",
    }),
};
