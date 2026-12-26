import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { createOfficeplaceOpenWalkGrid } from "../layouts/walkGrid";
import {
  OFFICEPLACE_DESK_ROW,
  OFFICEPLACE_ERRANDS,
  OFFICEPLACE_MAP,
  OFFICEPLACE_MDR_STAFF,
  OFFICEPLACE_RECEPTIONIST,
  OFFICEPLACE_STATIONS,
  OFFICEPLACE_WAITING,
  OFFICEPLACE_ZONES,
} from "../layouts/officeplaceLayout";

/**
 * lg-hive-office-2786 C5 / design D2 — the wall sign in `officeplace/floor-bg.png`.
 *
 * The sign's *text* is read by the visual lane's screenshot; no decoder ships in this
 * client (no pngjs, no sharp, no canvas), so a test cannot read glyphs or compare pixels.
 * What a test can hold is everything around the edit: that the edit happened at all, that
 * the image kept its geometry, and that the collision and placement data traced against
 * this image was not touched to make the edit fit.
 */

const FLOOR_BG = path.resolve(__dirname, "../../../assets/hive/officeplace/floor-bg.png");
const CLIENT_SRC_ROOT = path.resolve(__dirname, "../../..");

/** The image as committed before the sign edit, at 7df08c4630. */
const PRE_EDIT_SHA256 = "3554e9efd95575dce72f8dafddd3bd907cc29e1341ccf0471b401db59decd7dd";

/**
 * D2's plate, re-measured against the file by the implementer. These bounds are the
 * *permitted* edit region; the test asserts only that they lie inside the image, because
 * nothing here can see which pixels actually moved.
 */
const PLATE = { x0: 747, y0: 522, x1: 806, y1: 568 } as const;

const EXPECTED = { width: 998, height: 656 } as const;

/**
 * The officeplace walk grid, station/desk/zone/errand/NPC coordinates and the receptionist,
 * as committed on the base this branch sits on. Every one of them was hand-traced against
 * this image, so the sign edit must leave all of them byte-identical. A fingerprint rather
 * than a hundred assertions: a change anywhere in the collision or placement data fails
 * here and names itself in `officeplaceFloorPlan.test.ts`'s own geometry cases.
 *
 * Re-baselined from 7df08c4630's bdf93b17… when `integration/lg-hive-office-2778` was
 * merged in: `lg-hive-workplace-71` (#1589) lengthened the desk row and dropped
 * `OFFICEPLACE_FLOOR_DESKS`'s unreachable seats, which moves the base's own value. This
 * branch's commits touch none of the modules the fingerprint reads — a doc comment in
 * `officeplaceFloorPlan.ts` and the deletion of `officeplaceProps.ts`, which is not in it
 * — so the value below is the base's, not a loosened guard.
 *
 * Re-baselined again at verify: the desk entry imported a name that does not exist
 * (`OFFICEPLACE_DESKS`), which jest's type-stripping transform resolved to `undefined`, so
 * the desk row was silently absent from the digest while `tsc` failed on the import. The
 * name is `OFFICEPLACE_DESK_ROW`; `client/src/lib/hive/layouts/` is byte-identical to
 * `main`, so this value is still the base's.
 */
const COLLISION_FINGERPRINT = "6ad1364150ba4e6d7587a94d3988b43774ca3401fdd888254391d6c296523ff1";

function readPngHeader(file: string): { signatureOk: boolean; width: number; height: number; bitDepth: number; colorType: number } {
  const head = Buffer.alloc(26);
  const fd = fs.openSync(file, "r");
  try {
    fs.readSync(fd, head, 0, head.length, 0);
  } finally {
    fs.closeSync(fd);
  }
  return {
    signatureOk: head.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])),
    width: head.readUInt32BE(16),
    height: head.readUInt32BE(20),
    bitDepth: head.readUInt8(24),
    colorType: head.readUInt8(25),
  };
}

function collisionFingerprint(): string {
  const grid = createOfficeplaceOpenWalkGrid();
  const { width, height } = OFFICEPLACE_MAP;
  const rows: string[] = [];
  for (let y = 0; y < height; y += 1) {
    let row = "";
    for (let x = 0; x < width; x += 1) row += grid.isWalkable(x, y) ? "1" : "0";
    rows.push(row);
  }
  return createHash("sha256")
    .update(
      JSON.stringify({
        map: OFFICEPLACE_MAP,
        grid: rows,
        stations: OFFICEPLACE_STATIONS,
        desks: OFFICEPLACE_DESK_ROW,
        waiting: OFFICEPLACE_WAITING,
        zones: OFFICEPLACE_ZONES,
        errands: OFFICEPLACE_ERRANDS,
        mdr: OFFICEPLACE_MDR_STAFF,
        receptionist: OFFICEPLACE_RECEPTIONIST,
      }),
    )
    .digest("hex");
}

function walkSourceFiles(root: string): string[] {
  const out: string[] = [];
  const stack = [root];
  while (stack.length) {
    const dir = stack.pop()!;
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "node_modules") stack.push(full);
      } else if (/\.(ts|tsx|md|json)$/.test(entry.name)) {
        out.push(full);
      }
    }
  }
  return out;
}

describe("officeplace/floor-bg.png — the sign edit (C5, D2)", () => {
  it("is still a 998x656 PNG in the same pixel format", () => {
    const header = readPngHeader(FLOOR_BG);
    expect(header.signatureOk).toBe(true);
    expect({ width: header.width, height: header.height }).toEqual(EXPECTED);
    // 8-bit RGBA, as committed. Flattening the alpha channel to composite the plate would
    // change how the scenery layer blends, which no dimension check can see.
    expect({ bitDepth: header.bitDepth, colorType: header.colorType }).toEqual({ bitDepth: 8, colorType: 6 });
  });

  it("has actually been edited — the committed file is no longer the pre-edit image", () => {
    // Weakness this kills: every other assertion about the sign is satisfied by not
    // touching the image at all. Without a decoder this is the only in-repo evidence that
    // the edit happened; the sign's *text* is the visual lane's screenshot (D2, C10).
    const sha = createHash("sha256").update(fs.readFileSync(FLOOR_BG)).digest("hex");
    expect(sha).not.toBe(PRE_EDIT_SHA256);
  });

  it("keeps the permitted edit region inside the image", () => {
    const header = readPngHeader(FLOOR_BG);
    expect(PLATE.x0).toBeGreaterThanOrEqual(0);
    expect(PLATE.y0).toBeGreaterThanOrEqual(0);
    expect(PLATE.x1).toBeLessThan(header.width);
    expect(PLATE.y1).toBeLessThan(header.height);
    // The plate is a ~59x46 patch, not a region that could swallow the floor it sits on.
    expect(PLATE.x1 - PLATE.x0).toBeLessThan(80);
    expect(PLATE.y1 - PLATE.y0).toBeLessThan(80);
  });
});

describe("officeplace collision and placement data is untouched by the sign edit (C5)", () => {
  it("fingerprints the walk grid, stations, desks, zones, errands and NPC coordinates unchanged", () => {
    // AC3 forbids touching officeplaceFloorPlan.ts or walkGrid.ts. Every coordinate in them
    // was traced against this image; re-rendering or re-cropping the image and then nudging
    // a coordinate to match would pass officeplaceFloorPlan.test.ts's relative geometry
    // assertions. This pins the absolute data.
    expect(collisionFingerprint()).toBe(COLLISION_FINGERPRINT);
  });
});

describe("no assertion hard-codes the sign's old text (C5)", () => {
  /**
   * `dunder_mifflin` is the legacy *persisted* skin id, aliased to "officeplace" in
   * `skins.ts:13` and asserted in `skins.test.ts`. Dropping it would strand every
   * uiStore that still holds the old value, so it is permitted by name — it is a
   * migration key, not the sign's text.
   */
  const PERMITTED = /dunder_mifflin/gi;

  it("names neither reading of the old plate text as a rendered or asserted string", () => {
    // The ticket says the sign reads MINDER; at 6x it reads RUNDER. The plate is repainted
    // either way, so no assertion may depend on which — and a test that pinned the old
    // string would reintroduce, as source, exactly the words the art edit removes.
    //
    // DUNDER is in the pattern deliberately, and goes one word beyond C5's letter: today
    // `layouts/officeplaceFloorPlan.ts:2` opens "Dunder Mifflin Scranton floor plan, as
    // data." That is the same public-repo exposure this ticket exists to reduce, it is a
    // docstring rather than the collision data AC3 protects (which the fingerprint above
    // pins), and it costs one word. Flagged to the implementer rather than hidden here.
    const banned = /(MINDER|RUNDER|DUNDER)[\s_-]*MIFFLIN/i;
    const offenders = walkSourceFiles(CLIENT_SRC_ROOT)
      .filter((file) => file !== __filename)
      .filter((file) => banned.test(fs.readFileSync(file, "utf-8").replace(PERMITTED, "")))
      .map((file) => path.relative(CLIENT_SRC_ROOT, file))
      .sort();
    expect(offenders).toEqual([]);
  });
});
