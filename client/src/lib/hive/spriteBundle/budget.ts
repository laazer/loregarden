// kept-for: lg-hive-office-2781 - test-design stub; implement stage writes the measurement (spec 0c0bf5b2 R7)
import type { SpriteBundle } from "./types";

export const HIVE_CAST_SIZE = 31;

export const HIVE_CHARACTER_SPRITE_BUDGET_BYTES = 8 * 1024 * 1024;

export interface CharacterPayload {
  measuredBytes: number;
  charactersCounted: number;
  projected31Bytes: number;
}

export function measureCharacterPayload(
  _bundle: SpriteBundle,
  _legacyBytes: Record<string, number>,
): CharacterPayload {
  throw new Error("measureCharacterPayload is not implemented");
}
