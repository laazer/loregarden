// used-by: client/src/dev/hiveGallery/__tests__/replay.test.ts - dev-only entry client/hive-gallery.html
import type { HIVE_RUN_FIXTURES } from "../../test/hiveRunFixtures";

/**
 * One gallery case: a recorded fixture's 0-based inclusive line window, replayed poll by poll.
 * Adding a case is one fixture plus one row here.
 */
export interface GalleryCase {
  id: string;
  rule: string;
  title: string;
  fixture: keyof typeof HIVE_RUN_FIXTURES;
  fromLine: number;
  toLine: number;
  /** The ledger status the final poll reports; the fixture's own status when omitted. */
  finalStatus?: string;
  /** The replay's poll interval; `POLL_MS` when omitted. */
  pollMs?: number;
  /** One sentence naming what the final frame must show. */
  expect: string;
}

/**
 * The named act cases, each window and final frame measured over the real `buildToolActs`
 * (spec 123ee12e, table R-D). `replay.test.ts` asserts every row's final frame.
 */
export const GALLERY_CASES: readonly GalleryCase[] = [
  {
    id: "burst",
    rule: "R1",
    title: "40-call burst in one poll",
    fixture: "BUSY",
    fromLine: 93,
    toLine: 172,
    finalStatus: "running",
    expect:
      "All 40 calls arrive in one poll as 28 acts and the floor shows only the newest, shell python3 (+1), with lag 0 and nothing queued.",
  },
  {
    id: "failure-dwell",
    rule: "R2/R3",
    title: "Failure pre-empts a newer act",
    fixture: "FAILED_CALL",
    fromLine: 10,
    toLine: 14,
    finalStatus: "running",
    expect: "The failed sed is shown 600 ms ahead of the newer sed; failures skipped 0.",
  },
  {
    id: "failures-skipped",
    rule: "R3",
    title: "Second failure counted, not dropped",
    fixture: "FAILED_CALL",
    fromLine: 10,
    toLine: 27,
    finalStatus: "running",
    pollMs: 17_000,
    expect:
      "Both failures arrive unshown in one poll: the newest, control create ticket, is shown with lag 0 and the other is counted, failures skipped 1.",
  },
  {
    id: "waiting",
    rule: "waiting",
    title: "Run waiting on permission",
    fixture: "FAILED_CALL",
    fromLine: 0,
    toLine: 4,
    finalStatus: "awaiting_permission",
    expect: "Phase is waiting and the agent row reads waiting for you, with the shell echo act still running.",
  },
  {
    id: "ended-mid-act",
    rule: "R4",
    title: "Run ends mid-act",
    fixture: "FAILED_CALL",
    fromLine: 10,
    toLine: 14,
    finalStatus: "cancelled",
    expect:
      "The run's status wins: phase ended, the open sed is unknown and shown, the unshown failure does not pre-empt it, and the agent row reads cancelled.",
  },
  {
    id: "no-call-lines",
    rule: "R6",
    title: "Adapter with no call lines",
    fixture: "NO_CALLS",
    fromLine: 4,
    toLine: 6,
    expect: "No acts and activity unknown: the agent row says the cursor adapter does not log tool calls, never idle.",
  },
  {
    id: "midnight",
    rule: "R7",
    title: "Log crossing midnight",
    fixture: "MIDNIGHT",
    fromLine: 84,
    toLine: 100,
    finalStatus: "running",
    expect: "Two acts in log order across midnight: the 00:00:00 files act tops the feed above the 23:58:47 shell act.",
  },
];
