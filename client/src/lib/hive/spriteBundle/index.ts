import { HIVE_SPRITE_BUNDLE_SOURCE } from "./bundleData";
import { parseSpriteBundle } from "./parse";
import type { BundleCharacterSprites, SpriteBundle } from "./types";

export {
  HIVE_CAST_SIZE,
  HIVE_CHARACTER_SPRITE_BUDGET_BYTES,
  measureCharacterPayload,
  type CharacterPayload,
} from "./budget";

export const EMPTY_SPRITE_BUNDLE: SpriteBundle = {
  bundleVersion: "",
  characters: {},
  requiredAnimations: [],
  fileBytes: {},
};

/**
 * The imported bundle, parsed once. A structurally bad import throws here, at module
 * load, and the jest parse test loads this module, so it fails CI instead of the floor.
 */
export const HIVE_SPRITE_BUNDLE: SpriteBundle = HIVE_SPRITE_BUNDLE_SOURCE
  ? parseSpriteBundle(HIVE_SPRITE_BUNDLE_SOURCE.manifest, HIVE_SPRITE_BUNDLE_SOURCE.urls)
  : EMPTY_SPRITE_BUNDLE;

/** The bundle character drawn for a Hive character id: identical ids only (lg-hive-workplace-74 owns names). */
export function bundleCharacterFor(
  id: string,
  bundle: SpriteBundle = HIVE_SPRITE_BUNDLE,
): BundleCharacterSprites | null {
  return Object.hasOwn(bundle.characters, id) ? bundle.characters[id] : null;
}
