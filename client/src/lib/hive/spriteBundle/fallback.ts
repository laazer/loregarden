import type {
  BundleAnimation,
  BundleCharacterSprites,
  HiveDirection,
  ResolvedDirection,
  SpriteBundle,
} from "./types";

/**
 * The one stated table for a missing animation: it is drawn as this one instead.
 * A missing direction resolves through `resolveDirection` below: the east/west mirror,
 * else south, else the first drawn in north, east, south, west order.
 */
export const ANIMATION_FALLBACK: Readonly<Record<string, string>> = {
  walk: "idle",
  typing: "idle",
  reading: "idle",
  carry_folder: "idle",
  handoff: "idle",
};

export const DIRECTION_ORDER: readonly HiveDirection[] = ["north", "east", "south", "west"];

const MIRROR_OF: Partial<Record<HiveDirection, HiveDirection>> = { east: "west", west: "east" };

/** What a substitution that cannot be resolved at all is drawn as. */
export const LEGACY_SPRITE_LABEL = "legacy sprite";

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

function drawable(animation: BundleAnimation | undefined): BundleAnimation | null {
  return animation && Object.keys(animation.directions).length > 0 ? animation : null;
}

function resolveDirection(
  animation: BundleAnimation,
  wanted: HiveDirection,
): { resolved: ResolvedDirection; label: string | null } | null {
  const own = animation.directions[wanted];
  if (own) return { resolved: own, label: null };
  const opposite = MIRROR_OF[wanted];
  const mirrorSource = opposite ? animation.directions[opposite] : undefined;
  if (opposite && mirrorSource) {
    return {
      resolved: { ...mirrorSource, direction: wanted, mirrored: !mirrorSource.mirrored },
      label: `mirror of ${opposite}`,
    };
  }
  for (const fallback of ["south" as const, ...DIRECTION_ORDER]) {
    const drawn = animation.directions[fallback];
    if (drawn) return { resolved: drawn, label: fallback };
  }
  return null;
}

/** The animation and direction a character is drawn with, and what was substituted to get there. */
export function resolveAnimation(
  character: BundleCharacterSprites,
  name: string,
  direction: HiveDirection,
): ResolvedAnimation | null {
  let animationName = name;
  let animation = drawable(character.animations[name]);
  if (!animation && ANIMATION_FALLBACK[name]) {
    animationName = ANIMATION_FALLBACK[name];
    animation = drawable(character.animations[animationName]);
  }
  if (!animation) return null;
  const resolved = resolveDirection(animation, direction);
  if (!resolved) return null;
  const animationSub = animationName === name ? {} : { animation: animationName };
  const directionSub = resolved.label === null ? {} : { direction: resolved.label };
  const substituted = { ...animationSub, ...directionSub };
  return {
    animation: animationName,
    direction: resolved.resolved,
    substituted: Object.keys(substituted).length > 0 ? substituted : null,
  };
}

function drawnAs(resolved: ResolvedAnimation | null, wanted: HiveDirection): string | null {
  if (!resolved) return LEGACY_SPRITE_LABEL;
  const { substituted } = resolved;
  if (!substituted) return null;
  if (substituted.animation) return `${substituted.animation} (${substituted.direction ?? wanted})`;
  return substituted.direction ?? null;
}

/** Every substitution in the bundle, grouped by character id, in required-animation then N,E,S,W order. */
export function listSpriteFallbacks(bundle: SpriteBundle): SpriteFallbackGroup[] {
  const groups: SpriteFallbackGroup[] = [];
  for (const characterId of Object.keys(bundle.characters).sort()) {
    const character = bundle.characters[characterId];
    const substitutions: SpriteSubstitution[] = [];
    for (const animation of bundle.requiredAnimations) {
      for (const direction of DIRECTION_ORDER) {
        const label = drawnAs(resolveAnimation(character, animation, direction), direction);
        if (label) substitutions.push({ animation, direction, drawnAs: label });
      }
    }
    if (substitutions.length > 0) groups.push({ characterId, substitutions });
  }
  return groups;
}
