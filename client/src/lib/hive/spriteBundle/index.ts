// kept-for: lg-hive-office-2781 - test-design stub; implement stage parses HIVE_SPRITE_BUNDLE_SOURCE (spec 0c0bf5b2 R2)
import type { BundleCharacterSprites, SpriteBundle } from "./types";

export const HIVE_SPRITE_BUNDLE: SpriteBundle = {
  bundleVersion: "",
  characters: {},
  requiredAnimations: [],
};

export function bundleCharacterFor(_id: string): BundleCharacterSprites | null {
  throw new Error("bundleCharacterFor is not implemented");
}
