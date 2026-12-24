// used-by: client/src/dev/hiveGallery/__tests__/replay.test.ts - dev-only entry hive-gallery.html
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

/** Contract stub: the spec's seven rows (artifact 123ee12e) are written by the implement stage. */
export const GALLERY_CASES: readonly GalleryCase[] = [];
