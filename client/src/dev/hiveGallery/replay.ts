// used-by: client/src/dev/hiveGallery/__tests__/replay.test.ts - dev-only entry hive-gallery.html
import type { LogLine } from "../../api/runLogTypes";
import type { HiveRunFixture } from "../../test/hiveRunFixtures";
import type { GalleryCase } from "./cases";

/** What one simulated poll of a case returns. */
export interface ReplayFrame {
  /** The same array reference for every call within one poll. */
  lines: readonly LogLine[];
  status: string;
  pollIndex: number;
  pollCount: number;
  final: boolean;
}

function notBuilt(name: string): Error {
  return new Error(`${name} is a contract stub; the implement stage of lg-hive-office-2870 builds it`);
}

/** `null` when the case can replay; otherwise the D11 message naming the bad window. */
export function checkCase(_galleryCase: GalleryCase, _fixture: HiveRunFixture | undefined): string | null {
  throw notBuilt("checkCase");
}

export function pollCount(_galleryCase: GalleryCase, _fixture: HiveRunFixture): number {
  throw notBuilt("pollCount");
}

export function frameAt(_galleryCase: GalleryCase, _fixture: HiveRunFixture, _sceneElapsedMs: number): ReplayFrame {
  throw notBuilt("frameAt");
}
