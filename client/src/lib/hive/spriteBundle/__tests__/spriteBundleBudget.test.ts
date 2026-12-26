import fs from "node:fs";
import path from "node:path";

import {
  HIVE_CAST_SIZE,
  HIVE_CHARACTER_SPRITE_BUDGET_BYTES,
  measureCharacterPayload,
} from "../budget";
import { parseSpriteBundle } from "../parse";
import { HIVE_SPRITE_BUNDLE } from "../index";
import { HIVE_MANIFEST_DATA, type HiveManifestJson } from "../../manifestData";

/**
 * `hasNamedCast` is the manifest flag this ticket adds (spec R3). Read through a narrow
 * accessor rather than the type, so this file type-checks both before the field exists and
 * after — the assertion is on the value either way, and `undefined` fails it.
 */
function hasNamedCast(manifest: HiveManifestJson): boolean | undefined {
  return (manifest as { hasNamedCast?: boolean }).hasNamedCast;
}

const EXAMPLE_MANIFEST_PATH = path.resolve(__dirname, "../contract/example/manifest.json");
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

/**
 * THE SHIPPED PAYLOAD IS ZERO, AND THIS SUITE SAYS SO RATHER THAN PRETENDING OTHERWISE.
 *
 * lg-hive-office-2786 deleted the 13 `officeplace/cast/*.png` likeness sprites, and
 * `HIVE_SPRITE_BUNDLE_SOURCE` is still null (`bundleData.ts:4`). So the measured character
 * payload is genuinely 0 bytes, and "0 <= 8 MiB" is NOT a budget guarantee — it is the
 * arithmetic of having nothing to weigh. The real check returns when
 * blob-sprite-studio-227's bundle lands and `charactersCounted` goes above zero; until
 * then the per-character projection is gated on that, so this file cannot report a
 * budget it never exercised. `measureCharacterPayload` itself stays under test by the
 * vendored-example case below, which measures real bytes.
 */
describe("Hive character sprite payload budget (R7)", () => {
  it("ships no legacy cast payload at all", () => {
    // The 13 PNGs are deleted, so nothing may re-declare them: a manifest that named a
    // deleted path would make the measurement below throw on statSync rather than read 0.
    expect(HIVE_MANIFEST_DATA.officeplace.legacyCast).toBeUndefined();
    expect(hasNamedCast(HIVE_MANIFEST_DATA.officeplace)).toBe(true);
  });

  it("keeps measured and 31-character projected payload at or under 8 MiB", () => {
    expect(HIVE_CAST_SIZE).toBe(31);
    expect(HIVE_CHARACTER_SPRITE_BUDGET_BYTES).toBe(8 * 1024 * 1024);

    const { measuredBytes, charactersCounted, projected31Bytes } = measureCharacterPayload(
      HIVE_SPRITE_BUNDLE,
      {},
    );

    // Spec R7 requires printing both numbers for the test log.
    // eslint-disable-next-line no-console
    console.log(
      `measured=${measuredBytes} charactersCounted=${charactersCounted} ` +
        `projected31=${projected31Bytes} budget=${HIVE_CHARACTER_SPRITE_BUDGET_BYTES}`,
    );

    expect(measuredBytes).toBeGreaterThanOrEqual(0);
    expect(measuredBytes).toBeLessThanOrEqual(HIVE_CHARACTER_SPRITE_BUDGET_BYTES);

    if (charactersCounted === 0) {
      // No bundle, no legacy cast: there is nothing to project from, and claiming a
      // projection here would be a number invented from a division by zero.
      expect(measuredBytes).toBe(0);
      expect(projected31Bytes).toBe(0);
      return;
    }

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
