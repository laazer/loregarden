// used-by: client/src/dev/hiveGallery/__tests__/replay.test.ts - dev-only entry client/hive-gallery.html
import type { LogLine } from "../../api/runLogTypes";
import { POLL_MS } from "../../components/dashboard/hive/hiveMapText";
import { absoluteLogTimes } from "../../lib/hive/toolActs";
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

/** Every poll's revealed prefix of one case's window, built once. */
interface CasePolls {
  fixture: HiveRunFixture;
  prefixes: readonly (readonly LogLine[])[];
}

const POLLS = new WeakMap<GalleryCase, CasePolls>();

/** Same prefix array whenever two polls reveal the same lines, as the live query's structural sharing does. */
function buildPolls(galleryCase: GalleryCase, fixture: HiveRunFixture): CasePolls {
  const window = fixture.lines.slice(galleryCase.fromLine, galleryCase.toLine + 1);
  const times = absoluteLogTimes(fixture.started_at, window.map((line) => line.time));
  const pollMs = galleryCase.pollMs ?? POLL_MS;
  const first = times[0] ?? 0;
  const count = 1 + Math.ceil(((times[times.length - 1] ?? first) - first) / pollMs);
  const prefixes: (readonly LogLine[])[] = [];
  let revealed = 0;
  let previous: readonly LogLine[] | null = null;
  for (let poll = 0; poll < count; poll += 1) {
    const cutoff = first + poll * pollMs;
    let end = revealed;
    while (end < times.length && times[end] <= cutoff) end += 1;
    const prefix: readonly LogLine[] = previous !== null && end === revealed ? previous : window.slice(0, end);
    prefixes.push(prefix);
    previous = prefix;
    revealed = end;
  }
  return { fixture, prefixes };
}

function polls(galleryCase: GalleryCase, fixture: HiveRunFixture): CasePolls {
  const known = POLLS.get(galleryCase);
  if (known && known.fixture === fixture) return known;
  const built = buildPolls(galleryCase, fixture);
  POLLS.set(galleryCase, built);
  return built;
}

/** `null` when the case can replay; otherwise the D11 message naming the bad window. */
export function checkCase(galleryCase: GalleryCase, fixture: HiveRunFixture | undefined): string | null {
  const { id, fromLine, toLine } = galleryCase;
  const where = `lines ${fromLine}–${toLine}`;
  if (fixture === undefined) {
    return `Case ${id} can't replay: ${where} name fixture ${galleryCase.fixture}, which is not in hiveRunFixtures.ts. Fix its row in cases.ts.`;
  }
  const n = fixture.lines.length;
  if (fromLine < 0 || toLine >= n || fromLine > toLine) {
    return `Case ${id} can't replay: ${where} are outside ${fixtureFile(galleryCase)} (${n} lines). Fix its row in cases.ts.`;
  }
  return null;
}

/** The fixture's file name under `src/test/fixtures/hive-runs/`: `FAILED_CALL` is `failed-call.json`. */
export function fixtureFile(galleryCase: GalleryCase): string {
  return `${galleryCase.fixture.toLowerCase().replace(/_/g, "-")}.json`;
}

export function pollCount(galleryCase: GalleryCase, fixture: HiveRunFixture): number {
  return polls(galleryCase, fixture).prefixes.length;
}

/**
 * The poll a replay `sceneElapsedMs` into the case has reached: the window lines logged by
 * then, and the status the ledger reports. Quantised to whole polls, because the act model
 * measures a dwell by the act it showed last poll; stepping per frame would end every dwell at
 * once. The status is `running` until the window's last line is revealed.
 */
export function frameAt(galleryCase: GalleryCase, fixture: HiveRunFixture, sceneElapsedMs: number): ReplayFrame {
  const { prefixes } = polls(galleryCase, fixture);
  const count = prefixes.length;
  const pollMs = galleryCase.pollMs ?? POLL_MS;
  const pollIndex = Math.min(Math.floor(Math.max(0, sceneElapsedMs) / pollMs), count - 1);
  const final = pollIndex === count - 1;
  return {
    lines: prefixes[pollIndex],
    status: final ? (galleryCase.finalStatus ?? fixture.status) : "running",
    pollIndex,
    pollCount: count,
    final,
  };
}
