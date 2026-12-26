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

/**
 * What a character with no drawable animation at all is drawn as. Only that case: a
 * character the bundle covers is drawn from its standing pose (`resolveStandingPose`),
 * even when the animation asked for is absent, so labelling such a row "legacy sprite"
 * would name a PNG that no longer exists (lg-hive-office-2786).
 */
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

/**
 * The frame a character stands in: `idle` where the bundle ships one, else the first
 * drawable animation in the bundle's required order, else any animation it draws, by name.
 *
 * A bundle may legitimately ship without `idle` — `sprite_bundle.v1.schema.json` requires
 * no animation by name, and ANIMATION_FALLBACK above maps every other required animation
 * TO idle while giving idle no fallback of its own. A covered character that resolved to
 * nothing would silently drop out of the floor's cast and be painted as a role portrait
 * with nothing saying why (lg-hive-office-2786).
 */
export function resolveStandingPose(
  character: BundleCharacterSprites,
  requiredAnimations: readonly string[] = [],
): ResolvedAnimation | null {
  const names = ["idle", ...requiredAnimations, ...Object.keys(character.animations).sort()];
  for (const name of names) {
    const resolved = resolveAnimation(character, name, "south");
    if (resolved) return resolved;
  }
  return null;
}

function drawnAs(
  character: BundleCharacterSprites,
  resolved: ResolvedAnimation | null,
  wanted: HiveDirection,
  requiredAnimations: readonly string[],
): string | null {
  if (!resolved) {
    // Not "legacy sprite": the floor draws this character from its standing pose.
    const standing = resolveStandingPose(character, requiredAnimations);
    if (!standing) return LEGACY_SPRITE_LABEL;
    return `${standing.animation} (${standing.direction.direction})`;
  }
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
        const label = drawnAs(
          character,
          resolveAnimation(character, animation, direction),
          direction,
          bundle.requiredAnimations,
        );
        if (label) substitutions.push({ animation, direction, drawnAs: label });
      }
    }
    if (substitutions.length > 0) groups.push({ characterId, substitutions });
  }
  return groups;
}
