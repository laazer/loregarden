/**
 * The crop of one frame: one pure function with two callers (plan decision 4, D8).
 *
 * `HiveSprite` already answers this for the standing pose and the floor's loop has to
 * answer it again for an animated frame. Two copies drift on the mirrored
 * `transformOrigin` — the part nobody checks by eye, and the one thing that makes a
 * mirrored west walk land on the same feet as an east one.
 */

import type { CSSProperties } from "react";

import type { SpritePoint, SpriteRect, SpriteSize } from "./types";

/** One frame of one sheet, as much of it as the crop needs to know. */
export interface SpriteCropFrame {
  sheetUrl: string;
  rect: SpriteRect;
  /** The manifest ROOT anchor (parse.ts:260), about which a mirrored frame pivots. */
  footAnchor: SpritePoint;
  mirrored: boolean;
}

/**
 * Where a cell sits in its sheet, as a background-position percentage. `sheet ===
 * cell` makes the denominator zero; unguarded that is NaN or Infinity, which the
 * browser silently ignores, so the body draws its top-left corner and nothing
 * reports it.
 */
export function percentOffset(offset: number, sheet: number, cell: number): number {
  return sheet === cell ? 0 : (offset / (sheet - cell)) * 100;
}

/**
 * The style that draws one frame. `sheet` is `null` until the probe has reported the
 * sheet's natural size: no background is written then, because a crop placed against
 * a guessed size draws the wrong cell, which is worse than an empty box of the right
 * shape (D8's loading state).
 *
 * The mirror pivots about the foot anchor across and the bottom of the box down, so
 * a mirrored west walk lands on the same feet as the east one it is mirrored from. A
 * pivot at the box centre swings the body half a frame sideways, which reads as bad
 * art rather than as bad maths.
 */
export function cropStyle(frame: SpriteCropFrame, sheet: SpriteSize | null): CSSProperties {
  const { rect, footAnchor, mirrored } = frame;
  const style: CSSProperties = { aspectRatio: `${rect.w} / ${rect.h}` };
  if (mirrored) {
    style.transform = "scaleX(-1)";
    style.transformOrigin = `${(footAnchor.x / rect.w) * 100}% 100%`;
  }
  if (sheet) {
    style.backgroundImage = `url("${frame.sheetUrl}")`;
    style.backgroundSize = `${(sheet.w / rect.w) * 100}% ${(sheet.h / rect.h) * 100}%`;
    style.backgroundPosition = `${percentOffset(rect.x, sheet.w, rect.w)}% ${percentOffset(rect.y, sheet.h, rect.h)}%`;
  }
  return style;
}
