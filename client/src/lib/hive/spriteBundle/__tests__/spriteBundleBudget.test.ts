import fs from "node:fs";
import path from "node:path";

import {
  HIVE_CAST_SIZE,
  HIVE_CHARACTER_SPRITE_BUDGET_BYTES,
  measureCharacterPayload,
} from "../budget";
import { parseSpriteBundle } from "../parse";
import { HIVE_SPRITE_BUNDLE } from "../index";
import { HIVE_MANIFEST_DATA } from "../../manifestData";

const HIVE_ASSETS_ROOT = path.resolve(__dirname, "../../../../assets/hive");
const EXAMPLE_MANIFEST_PATH = path.resolve(__dirname, "../contract/example/manifest.json");
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

function readLegacyCastBytes(): Record<string, number> {
  const legacyCast = HIVE_MANIFEST_DATA.officeplace.legacyCast ?? {};
  const result: Record<string, number> = {};
  for (const [id, relPath] of Object.entries(legacyCast)) {
    const fullPath = path.join(HIVE_ASSETS_ROOT, relPath);
    result[id] = fs.statSync(fullPath).size;
  }
  return result;
}

describe("Hive character sprite payload budget (R7)", () => {
  it("keeps measured and 31-character projected payload at or under 8 MiB", () => {
    expect(HIVE_CAST_SIZE).toBe(31);
    expect(HIVE_CHARACTER_SPRITE_BUDGET_BYTES).toBe(8 * 1024 * 1024);

    const legacyBytes = readLegacyCastBytes();
    const { measuredBytes, charactersCounted, projected31Bytes } = measureCharacterPayload(
      HIVE_SPRITE_BUNDLE,
      legacyBytes,
    );

    // Spec R7 requires printing both numbers for the test log.
    // eslint-disable-next-line no-console
    console.log(
      `measured=${measuredBytes} projected31=${projected31Bytes} budget=${HIVE_CHARACTER_SPRITE_BUDGET_BYTES}`,
    );

    expect(charactersCounted).toBeGreaterThan(0);
    expect(measuredBytes).toBeGreaterThan(0);
    expect(measuredBytes).toBeLessThanOrEqual(HIVE_CHARACTER_SPRITE_BUDGET_BYTES);
    expect(projected31Bytes).toBe(
      Math.ceil(measuredBytes / charactersCounted) * HIVE_CAST_SIZE,
    );
    expect(projected31Bytes).toBeLessThanOrEqual(HIVE_CHARACTER_SPRITE_BUDGET_BYTES);
  });

  it("counts only character sheets (deduped) and excludes props on the vendored example", () => {
    const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
    const bundle = parseSpriteBundle(raw, EXAMPLE_URLS);
    const { measuredBytes, charactersCounted } = measureCharacterPayload(bundle, {});

    // hero/canonical.png (2232) + hero/walk.png (1203) = 3435; folder/canonical.png (225) excluded.
    expect(charactersCounted).toBe(1);
    expect(measuredBytes).toBe(3435);
  });
});
