/**
 * The crop of one frame, as one pure function with two callers (plan decision 4, D8).
 *
 * `HiveSprite.tsx:21-39` already answers this question for the standing pose; the
 * floor's loop has to answer it again for an animated frame. Two copies would drift
 * on the mirrored `transformOrigin` — the part nobody checks by eye and the one thing
 * that makes a mirrored west walk land on the same feet as an east one.
 *
 * Written before `crop.ts` exists.
 */

import { cropStyle, percentOffset } from "../crop";
import { exampleBundle, EXAMPLE_SHEET_PIXELS } from "../../../../test/hiveBundleFixture";
import type { SpritePoint, SpriteRect } from "../types";

const bundle = exampleBundle();
const hero = bundle.characters.pam!;
/** The manifest ROOT anchor: {x:60,y:167} of a 120x168 frame (parse.ts:260). */
const ANCHOR: SpritePoint = hero.footAnchor;
const WALK_SOUTH = hero.animations.walk!.directions.south!;
const WALK_EAST = hero.animations.walk!.directions.east!;

function crop(rect: SpriteRect, mirrored: boolean, sheet = EXAMPLE_SHEET_PIXELS) {
  return cropStyle({ sheetUrl: "/assets/hero/walk.png", rect, footAnchor: ANCHOR, mirrored }, sheet);
}

describe("the anchor is the contract (criterion 3, D8)", () => {
  it("reads the root foot anchor, not a per-character one", () => {
    expect(ANCHOR).toEqual({ x: 60, y: 167 });
    expect(hero.frameSize).toEqual({ w: 120, h: 168 });
  });

  it("pivots a mirrored frame about the anchor, 50% across and on the floor", () => {
    // 60/120 = 50%; `100%` is the bottom of the box, which is where the feet are.
    // A pivot at the box centre swings a mirrored body half a frame sideways.
    expect(crop(WALK_EAST.frames[0]!.rect, true).transformOrigin).toBe("50% 100%");
    expect(crop(WALK_EAST.frames[0]!.rect, true).transform).toBe("scaleX(-1)");
  });

  it("gives an unmirrored frame no transform at all", () => {
    // Mutation guard: writing `scaleX(1)` instead of nothing creates a stacking
    // context on every body on the floor.
    const style = crop(WALK_SOUTH.frames[0]!.rect, false);
    expect(style.transform).toBeUndefined();
    expect(style.transformOrigin).toBeUndefined();
  });

  it("places the anchor at the same point in every frame of a cycle", () => {
    // What 'the feet do not slide' means geometrically: every frame has the same
    // rect size, so the anchor's position inside the box never moves and the only
    // thing that advances is the body's tile.
    const origins = [...WALK_SOUTH.frames, ...WALK_EAST.frames].map(
      (frame) => crop(frame.rect, true).transformOrigin,
    );
    expect(new Set(origins).size).toBe(1);
    const ratios = [...WALK_SOUTH.frames, ...WALK_EAST.frames].map(
      (frame) => frame.rect.w / frame.rect.h,
    );
    expect(new Set(ratios).size).toBe(1);
  });

  it("holds the frame's box by aspect-ratio whether or not the sheet is measured", () => {
    expect(crop(WALK_SOUTH.frames[0]!.rect, false).aspectRatio).toBe("120 / 168");
    expect(cropStyle(
      { sheetUrl: "/assets/hero/walk.png", rect: WALK_SOUTH.frames[0]!.rect, footAnchor: ANCHOR, mirrored: false },
      null,
    ).aspectRatio).toBe("120 / 168");
  });
});

describe("the crop placement (D8, the loading state)", () => {
  it("writes no background until the probe has reported the sheet size", () => {
    // The 'Measuring sheet...' state: a crop placed against a guessed sheet size
    // draws the wrong cell, which is worse than an empty box of the right shape.
    const style = cropStyle(
      { sheetUrl: "/assets/hero/walk.png", rect: WALK_SOUTH.frames[0]!.rect, footAnchor: ANCHOR, mirrored: false },
      null,
    );
    expect(style.backgroundImage).toBeUndefined();
    expect(style.backgroundSize).toBeUndefined();
    expect(style.backgroundPosition).toBeUndefined();
  });

  it("scales the sheet so one cell fills the box", () => {
    // 240/120 = 200% across, 504/168 = 300% down.
    const style = crop(WALK_SOUTH.frames[0]!.rect, false);
    expect(style.backgroundSize).toBe("200% 300%");
    expect(style.backgroundImage).toBe('url("/assets/hero/walk.png")');
  });

  it("positions each frame of the cycle at its own cell, not all at the first", () => {
    // Mutation guard: an implementation that forgets the frame's rect.x draws
    // frame 0 forever and every animation test above it still passes.
    const [first, second] = WALK_EAST.frames;
    expect(crop(first!.rect, false).backgroundPosition).toBe("0% 0%");
    expect(crop(second!.rect, false).backgroundPosition).toBe("100% 0%");
    const south = WALK_SOUTH.frames;
    expect(crop(south[0]!.rect, false).backgroundPosition).toBe("0% 50%");
    expect(crop(south[1]!.rect, false).backgroundPosition).toBe("100% 50%");
  });
});

describe("percentOffset: the divide-by-zero guard", () => {
  it("returns 0 when the sheet is exactly one cell wide", () => {
    // sheet === cell makes the denominator zero. Without the guard this is
    // NaN or Infinity, which the browser silently ignores, so the body draws
    // its top-left corner and nothing reports it.
    expect(percentOffset(0, 120, 120)).toBe(0);
    expect(percentOffset(0, 168, 168)).toBe(0);
  });

  it("maps the first cell to 0% and the last to 100%", () => {
    expect(percentOffset(0, 240, 120)).toBe(0);
    expect(percentOffset(120, 240, 120)).toBe(100);
    expect(percentOffset(0, 504, 168)).toBe(0);
    expect(percentOffset(168, 504, 168)).toBe(50);
    expect(percentOffset(336, 504, 168)).toBe(100);
  });

  it("is finite for every cell of the example's sheets", () => {
    for (const frame of [...WALK_SOUTH.frames, ...WALK_EAST.frames]) {
      expect(Number.isFinite(percentOffset(frame.rect.x, EXAMPLE_SHEET_PIXELS.w, frame.rect.w))).toBe(true);
      expect(Number.isFinite(percentOffset(frame.rect.y, EXAMPLE_SHEET_PIXELS.h, frame.rect.h))).toBe(true);
    }
  });
});

describe("HiveSprite's standing pose draws through the same function", () => {
  it("produces the crop the existing standing-pose test asserts", () => {
    // HiveCssFloorBundle.test.tsx pins the standing cell at backgroundSize
    // '200% 300%' and backgroundPosition '0% 50%'. The extraction must not change
    // it: this is the regression that proves one function, two callers.
    const idleSouth = hero.animations.idle!.directions.south!;
    const style = cropStyle(
      {
        sheetUrl: "/assets/hero/canonical.png",
        rect: idleSouth.frames[0]!.rect,
        footAnchor: ANCHOR,
        mirrored: false,
      },
      EXAMPLE_SHEET_PIXELS,
    );
    expect(style.backgroundSize).toBe("200% 300%");
    expect(style.backgroundPosition).toBe("0% 50%");
    expect(style.transform).toBeUndefined();
  });
});
