import type { ChatMessageView } from "../../components/chat/chatUtils";
import { placeRunSteps } from "../ticketChatSteps";
import type { TimelineVisit } from "../ticketTimeline";

function message(id: string, at?: string): ChatMessageView {
  return { id, role: "user", content: id, created_at: at };
}

function step(key: string, started: string, ended: string | null): TimelineVisit {
  return {
    key,
    visit: {} as TimelineVisit["visit"],
    startedAt: new Date(started),
    endedAt: ended ? new Date(ended) : null,
    durationSeconds: null,
    active: ended === null,
    failedAttempts: [],
    latestRunSucceeded: true,
    outputs: [],
    errorCount: 0,
  };
}

const keys = (visits: TimelineVisit[]) => visits.map((v) => v.key);

describe("placeRunSteps", () => {
  test("puts each ended step after the last message written before it ended", () => {
    const placed = placeRunSteps(
      [message("m1", "2026-12-01T10:00:00Z"), message("m2", "2026-12-01T12:00:00Z")],
      [step("plan", "2026-12-01T10:30:00Z", "2026-12-01T11:00:00Z"), step("build", "2026-12-01T11:30:00Z", "2026-12-01T13:00:00Z")],
    );
    expect(keys(placed.after.get("m1") ?? [])).toEqual(["plan"]);
    expect(keys(placed.after.get("m2") ?? [])).toEqual(["build"]);
    expect(placed.leading).toEqual([]);
    expect(placed.trailing).toEqual([]);
  });

  test("places a step by where it ended, not where it started", () => {
    // Started before m2 was sent, finished after: it reads after m2.
    const placed = placeRunSteps(
      [message("m1", "2026-12-01T10:00:00Z"), message("m2", "2026-12-01T12:00:00Z")],
      [step("build", "2026-12-01T11:00:00Z", "2026-12-01T12:30:00Z")],
    );
    expect(placed.after.has("m1")).toBe(false);
    expect(keys(placed.after.get("m2") ?? [])).toEqual(["build"]);
  });

  test("keeps a running step after every message, even one sent after it started", () => {
    const placed = placeRunSteps(
      [message("m1", "2026-12-01T10:00:00Z"), message("m2", "2026-12-01T12:00:00Z")],
      [step("build", "2026-12-01T11:00:00Z", null), step("plan", "2026-12-01T09:00:00Z", "2026-12-01T09:30:00Z")],
    );
    expect(keys(placed.trailing)).toEqual(["build"]);
    expect(keys(placed.leading)).toEqual(["plan"]);
    expect(placed.after.size).toBe(0);
  });

  test("orders the steps at one place oldest first, whatever order the ledger gave", () => {
    const placed = placeRunSteps(
      [message("m1", "2026-12-01T10:00:00Z")],
      [step("b", "2026-12-01T11:00:00Z", "2026-12-01T12:00:00Z"), step("a", "2026-12-01T10:10:00Z", "2026-12-01T10:20:00Z")],
    );
    expect(keys(placed.after.get("m1") ?? [])).toEqual(["a", "b"]);
  });

  test("never anchors on a message with no timestamp", () => {
    const placed = placeRunSteps(
      [message("m1", "2026-12-01T10:00:00Z"), message("pending")],
      [step("plan", "2026-12-01T10:30:00Z", "2026-12-01T11:00:00Z")],
    );
    expect(keys(placed.after.get("m1") ?? [])).toEqual(["plan"]);
    expect(placed.after.has("pending")).toBe(false);
  });

  test("with no messages, ended steps lead and running steps trail", () => {
    const placed = placeRunSteps([], [step("plan", "2026-12-01T10:00:00Z", "2026-12-01T10:10:00Z"), step("build", "2026-12-01T10:20:00Z", null)]);
    expect(keys(placed.leading)).toEqual(["plan"]);
    expect(keys(placed.trailing)).toEqual(["build"]);
  });
});
