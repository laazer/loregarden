// kept-for: lg-hive-office-2781 - test-design stub; implement stage writes the resolution (spec 0c0bf5b2 R3)
import type { BundleCharacterSprites, HiveDirection, ResolvedDirection, SpriteBundle } from "./types";

export const ANIMATION_FALLBACK: Readonly<Record<string, string>> = {
  walk: "idle",
  typing: "idle",
  reading: "idle",
  carry_folder: "idle",
  handoff: "idle",
};

export interface ResolvedAnimation {
  animation: string;
  direction: ResolvedDirection;
  substituted: null | { animation?: string; direction?: string };
}

export interface SpriteSubstitution {
  animation: string;
  direction: HiveDirection;
  drawnAs: string;
}

export interface SpriteFallbackGroup {
  characterId: string;
  substitutions: SpriteSubstitution[];
}

export function resolveAnimation(
  _character: BundleCharacterSprites,
  _name: string,
  _direction: HiveDirection,
): ResolvedAnimation | null {
  throw new Error("resolveAnimation is not implemented");
}

export function listSpriteFallbacks(_bundle: SpriteBundle): SpriteFallbackGroup[] {
  throw new Error("listSpriteFallbacks is not implemented");
}
