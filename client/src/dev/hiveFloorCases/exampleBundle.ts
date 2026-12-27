/**
 * The vendored contract example, parsed in the browser.
 *
 * `lg-hive-office-2783`, spec R9/R10. `bundleData.ts` exports no bundle yet
 * (blobert's is blob-sprite-studio-227's) and `worldModel.ts` gives every body
 * `character: null`, so the live floor can draw no bundle sprite at all. This page
 * injects the example instead, which is the only way any animation criterion is
 * observable before those two land.
 *
 * The sheets are imported rather than pathed, so Vite hashes them and the test
 * transform stubs them — the same trick `spriteUrlMap.ts` already uses.
 */

import manifest from "../../lib/hive/spriteBundle/contract/example/manifest.json";
import folderCanonical from "../../lib/hive/spriteBundle/contract/example/folder/canonical.png";
import heroCanonical from "../../lib/hive/spriteBundle/contract/example/hero/canonical.png";
import heroWalk from "../../lib/hive/spriteBundle/contract/example/hero/walk.png";
import { parseSpriteBundle } from "../../lib/hive/spriteBundle/parse";
import type { SpriteBundle } from "../../lib/hive/spriteBundle/types";
import type { HiveCharacterId } from "../../lib/hive/cast";

/** The one character the example draws, renamed to a cast id a floor body can resolve. */
export const CASE_CHARACTER: HiveCharacterId = "pam";

/** Where the page links the reader to read the manifest it injected. */
export const EXAMPLE_MANIFEST_HREF =
  "/src/lib/hive/spriteBundle/contract/example/manifest.json";

const SHEET_URLS: Record<string, string> = {
  "folder/canonical.png": folderCanonical,
  "hero/canonical.png": heroCanonical,
  "hero/walk.png": heroWalk,
};

function parsed(withTyping: boolean): SpriteBundle {
  const raw = JSON.parse(JSON.stringify(manifest)) as {
    characters: { id: string; animations: { name: string; loop: boolean; directions: unknown[] }[] }[];
  };
  const character = raw.characters[0]!;
  character.id = CASE_CHARACTER;
  if (withTyping) {
    const walk = character.animations.find((animation) => animation.name === "walk")!;
    character.animations.push({ ...walk, name: "typing" });
  }
  return parseSpriteBundle(raw, SHEET_URLS);
}

/** The example exactly as vendored: `typing` and `reading` are missing on purpose. */
export const CASE_BUNDLE: SpriteBundle = parsed(false);

/**
 * The example with `typing` supplied from its `walk` frames, for the volume case only.
 *
 * Criterion 5 measures the frame budget at fifteen bodies, and the vendored example
 * has no `typing`: every working body falls back to a single-frame `idle`, D6's guard
 * schedules nothing, and the measurement would report the cost of a parked loop
 * rather than of fifteen stepping bodies. The matrix above keeps the vendored example
 * so the substitution stays visible; this copy exists so there is something to measure.
 */
export const CASE_BUNDLE_STEPPING: SpriteBundle = parsed(true);
