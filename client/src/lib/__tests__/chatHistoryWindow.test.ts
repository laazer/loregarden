import type { BaxterChatSnapshot, TriageMessage } from "../../api/chatTypes";
import { mergeChatSnapshot, prependEarlierPage } from "../chatHistoryWindow";

function msg(id: string, content = id): TriageMessage {
  return { id, role: "user", content, created_at: "2026-12-16T00:00:00Z" } as TriageMessage;
}

function snap(ids: string[], earlier: number | undefined, id = "s1"): BaxterChatSnapshot {
  return { id, messages: ids.map((m) => msg(m)), earlier_count: earlier } as BaxterChatSnapshot;
}

const ids = (s: BaxterChatSnapshot | undefined) => s?.messages.map((m) => m.id);

describe("mergeChatSnapshot", () => {
  it("keeps the older pages the cache holds when a poll brings the newest page", () => {
    // Loaded m1..m6 by paging back; the poll's window is m4..m7.
    const prev = snap(["m1", "m2", "m3", "m4", "m5", "m6"], 0);
    const next = snap(["m4", "m5", "m6", "m7"], 3);

    const merged = mergeChatSnapshot(prev, next);

    expect(ids(merged)).toEqual(["m1", "m2", "m3", "m4", "m5", "m6", "m7"]);
    expect(merged.earlier_count).toBe(0);
  });

  it("takes the server's copy of every message the poll carries", () => {
    const prev = snap(["m1", "m2"], 0);
    const next = { ...snap(["m2"], 1), messages: [msg("m2", "edited")] };

    expect(mergeChatSnapshot(prev, next).messages.map((m) => m.content)).toEqual(["m1", "edited"]);
  });

  it("drops the older pages rather than leave a gap when the windows do not meet", () => {
    const prev = snap(["m1", "m2"], 0);
    const next = snap(["m60", "m61"], 59);

    const merged = mergeChatSnapshot(prev, next);

    expect(ids(merged)).toEqual(["m60", "m61"]);
    expect(merged.earlier_count).toBe(59);
  });

  it("never joins another thread's history", () => {
    const prev = snap(["m1", "m2"], 0, "other");
    expect(ids(mergeChatSnapshot(prev, snap(["m2", "m3"], 1)))).toEqual(["m2", "m3"]);
  });

  it("passes through a server that sends the whole thread", () => {
    const prev = snap(["m1", "m2"], 0);
    expect(ids(mergeChatSnapshot(prev, snap(["m1", "m2", "m3"], undefined)))).toEqual(["m1", "m2", "m3"]);
  });
});

describe("prependEarlierPage", () => {
  it("puts the page in front and takes its count of what is still older", () => {
    const current = snap(["m4", "m5"], 3);

    const next = prependEarlierPage(current, "m4", { messages: [msg("m2"), msg("m3")], earlier_count: 1 });

    expect(ids(next)).toEqual(["m2", "m3", "m4", "m5"]);
    expect(next?.earlier_count).toBe(1);
  });

  it("discards a page fetched for a window the thread no longer starts at", () => {
    const current = snap(["m9"], 8);

    const next = prependEarlierPage(current, "m4", { messages: [msg("m3")], earlier_count: 2 });

    expect(next).toBe(current);
  });
});
