import type { SpriteBundle } from "./types";

/** Characters the Hive floor is planned to draw (the cast and role pools of init-hive-office-6). */
export const HIVE_CAST_SIZE = 31;

/**
 * Character sprites the Hive view may ship, bundle sheets plus legacy PNGs still drawn.
 * Operator default (question 04525240): ~270 KB per character at 31, against real bundle
 * frames of 3.6–6 KB each and 228,450 bytes for today's 13 legacy PNGs.
 */
export const HIVE_CHARACTER_SPRITE_BUDGET_BYTES = 8 * 1024 * 1024;

export interface CharacterPayload {
  measuredBytes: number;
  charactersCounted: number;
  projected31Bytes: number;
}

/**
 * Bytes of every sheet a bundle character draws from (each file once), plus the legacy
 * PNG of each character the bundle does not have. Props, floor and agent variants are not characters.
 */
export function measureCharacterPayload(
  bundle: SpriteBundle,
  legacyBytes: Record<string, number>,
): CharacterPayload {
  const sheets = new Set(Object.values(bundle.characters).flatMap((c) => c.sheetFiles));
  let measuredBytes = 0;
  for (const sheet of sheets) measuredBytes += bundle.fileBytes[sheet] ?? 0;
  let charactersCounted = Object.keys(bundle.characters).length;
  for (const [id, bytes] of Object.entries(legacyBytes)) {
    if (Object.hasOwn(bundle.characters, id)) continue;
    measuredBytes += bytes;
    charactersCounted += 1;
  }
  const projected31Bytes =
    charactersCounted === 0 ? 0 : Math.ceil(measuredBytes / charactersCounted) * HIVE_CAST_SIZE;
  return { measuredBytes, charactersCounted, projected31Bytes };
}
