/**
 * One body in one cell of the case table: one state, one direction, one held frame.
 *
 * `lg-hive-office-2783`, D13. It draws through the SAME functions the live floor
 * does — `resolveBodyAnimation`, `frameAt`, `cropStyle` — and differs only in where
 * the time comes from: the floor's tiered loop writes the crop imperatively at 15
 * fps, and a case holds a frame the reader chose. That is the real difference
 * between the two surfaces, so it is the only thing this file answers again.
 */

import { useEffect, useState, type ReactNode } from "react";

import { Button } from "../../components/ui/Button";
import { frameAt, resolveBodyAnimation } from "../../lib/hive/bodyAnimation";
import { cropStyle } from "../../lib/hive/spriteBundle/crop";
import {
  measureSheet,
  sheetSize,
  subscribeSheetSize,
} from "../../lib/hive/spriteBundle/sheetSize";
import type { HiveDirection, SpriteBundle, SpriteSize } from "../../lib/hive/spriteBundle/types";
import type { HiveAgentMotion } from "../../lib/hive/worldModel";

/** The design artifact's five states, verbatim where this page says them. */
export const MEASURING_COPY = "Measuring sheet…";
export const NO_CHARACTER_COPY =
  "No bundle character for this body — drawing its static sprite. A bundle arrives with blob-sprite-studio-227; bodies get character ids in lg-hive-workplace-74.";

export interface SheetState {
  size: SpriteSize | null;
  failed: boolean;
  retry: () => void;
}

/**
 * The sheet's natural size, from the cache every body on the page shares: fifteen
 * bodies on one sheet is one decode, not fifteen. A failure is not remembered as an
 * answer, so Retry really does re-probe.
 */
export function useSheetState(url: string | null): SheetState {
  const [size, setSize] = useState<SpriteSize | null>(() => (url ? sheetSize(url) : null));
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (url === null) return undefined;
    let live = true;
    setSize(sheetSize(url));
    setFailed(false);
    const unsubscribe = subscribeSheetSize(url, (next) => {
      if (!live) return;
      setSize(next);
      setFailed(next === null);
    });
    void measureSheet(url).then((next) => {
      if (!live) return;
      setSize(next);
      setFailed(next === null);
    });
    return () => {
      live = false;
      unsubscribe();
    };
  }, [url, attempt]);
  return { size, failed, retry: () => setAttempt((n) => n + 1) };
}

/** What the bundle had to substitute to draw this cell, in the reader's words. */
export function substitutionText(
  substituted: null | { animation?: string; direction?: string },
): string {
  if (!substituted) return "as authored";
  return [substituted.animation, substituted.direction].filter(Boolean).join(", ");
}

export interface CaseBodyProps {
  bundle: SpriteBundle;
  character: string;
  motion: HiveAgentMotion;
  direction: HiveDirection;
  /** Scene ms this case is held at. Frame 0 while the reader has not pressed Play. */
  elapsedMs: number;
}

/**
 * The cell's own error state, per cell on the gallery's precedent: one sheet failing
 * leaves every other cell drawing. The HTTP status the design's copy names is not
 * available — an `Image` probe reports failure and nothing else — so the sentence is
 * the design's with that parenthetical dropped rather than invented.
 */
function cellError(sheetUrl: string, onRetry: () => void): ReactNode {
  return (
    <p className="hive-floor-cases__alert" role="alert">
      {`Sheet ${sheetUrl} did not load. The other cells are unaffected. Retry, or open the manifest to check its files.`}
      <Button variant="secondary" compact onClick={onRetry}>
        Retry
      </Button>
    </p>
  );
}

export function CaseBody({
  bundle,
  character,
  motion,
  direction,
  elapsedMs,
}: CaseBodyProps): ReactNode {
  const draw = resolveBodyAnimation(bundle, character, motion, direction);
  const sheet = useSheetState(draw?.sheetUrl ?? null);
  if (!draw) return <p className="hive-floor-cases__empty">{NO_CHARACTER_COPY}</p>;
  if (sheet.failed) return cellError(draw.sheetUrl, sheet.retry);
  const index = draw.steps ? frameAt(draw.durations, elapsedMs, draw.loop) : 0;
  const frame = draw.frames[index]!;
  return (
    <>
      <div
        className="hive-floor-cases__body hive-sprite hive-sprite--sheet"
        data-case-facing={direction}
      >
        <div
          className="hive-sprite__cell"
          data-sprite-kind="bundle"
          data-sprite-frame={String(index)}
          style={cropStyle(
            {
              sheetUrl: draw.sheetUrl,
              rect: frame.rect,
              footAnchor: draw.footAnchor,
              mirrored: draw.mirrored,
            },
            sheet.size,
          )}
        />
      </div>
      {sheet.size === null ? (
        <p className="hive-floor-cases__pending">{MEASURING_COPY}</p>
      ) : null}
      <p className="hive-floor-cases__sub">{substitutionText(draw.substituted)}</p>
    </>
  );
}
