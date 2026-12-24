import { describeItemState, describeQueueState } from "../stateWords";
import type { ItemState, QueueState } from "../types";

const QUEUE_STATES: QueueState[] = [
  "empty",
  "normal",
  "growing",
  "full",
  "stalled",
  "retrying",
  "overflowing",
  "unavailable",
];
const ITEM_STATES: ItemState[] = [
  "queued",
  "running",
  "blocked",
  "failed",
  "passed",
  "expedited",
  "overdue",
  "unknown",
];

describe("queue scene state words", () => {
  it("gives every queue state its own non-empty sentence, quoting the measured thresholds", () => {
    const words = QUEUE_STATES.map(describeQueueState);
    expect(new Set(words).size).toBe(QUEUE_STATES.length);
    for (const w of words) expect(w.trim().length).toBeGreaterThan(0);
    expect(describeQueueState("growing")).toContain("56 min");
    expect(describeQueueState("stalled")).toContain("201 min");
  });

  it("gives every item state its own non-empty sentence", () => {
    const words = ITEM_STATES.map(describeItemState);
    expect(new Set(words).size).toBe(ITEM_STATES.length);
    for (const w of words) expect(w.trim().length).toBeGreaterThan(0);
    expect(describeItemState("overdue")).toContain("201 min");
  });

  it("returns the value itself for a string outside the union instead of throwing", () => {
    expect(describeQueueState("mystery" as unknown as QueueState)).toBe("mystery");
    expect(describeItemState("mystery" as unknown as ItemState)).toBe("mystery");
  });
});
