import type { CSSProperties } from "react";

import type { HiveCharacterId } from "./cast";
import { HIVE_CHARACTER_IDS } from "./cast";
import type { HiveCastVariant } from "./roleMap";
import type { HiveArtifactKind, HiveEventKind, HiveSkinId, HiveStationId } from "./skins";
import { HIVE_SKIN_IDS, HIVE_STATION_IDS } from "./skins";
import { HIVE_MANIFESTS } from "./manifests";
import { HIVE_SPRITE_URL_MAP } from "./spriteUrlMap";
import { HIVE_SPRITE_BUNDLE, bundleCharacterFor } from "./spriteBundle";
import { resolveAnimation } from "./spriteBundle/fallback";
import type { SpritePoint, SpriteRect, SpriteBundle } from "./spriteBundle/types";

/** A named character's sprite: a bundle standing pose, or its one-PNG legacy sprite. */
export type HiveCharacterSprite =
  | {
      kind: "bundle";
      standing: { sheetUrl: string; rect: SpriteRect; footAnchor: SpritePoint; mirrored: boolean };
      legacyUrl: string | null;
    }
  | { kind: "legacy"; url: string | null };

/** A character's sprite, or a skin's generic one where the character has no PNG of its own. */
export function withGenericFallback(
  sprite: HiveCharacterSprite | undefined,
  genericUrl: string | null,
): HiveCharacterSprite {
  if (!sprite) return { kind: "legacy", url: genericUrl };
  if (sprite.kind === "bundle") return { ...sprite, legacyUrl: sprite.legacyUrl ?? genericUrl };
  return { kind: "legacy", url: sprite.url ?? genericUrl };
}

function isDrawable(sprite: HiveCharacterSprite): boolean {
  return sprite.kind === "bundle" ? Boolean(sprite.standing.sheetUrl) : Boolean(sprite.url);
}

export interface HiveCssSpriteUrls {
  floor: string | null;
  scenery: string | null;
  agent: Record<HiveCastVariant, string | null>;
  /** Named cast, empty for skins that draw a single generic worker per role. */
  character: Partial<Record<HiveCharacterId, HiveCharacterSprite>>;
  station: Record<HiveStationId, string | null>;
  artifact: Record<HiveArtifactKind, string | null>;
  event: Record<HiveEventKind, string | null>;
}

const CAST: HiveCastVariant[] = ["worker", "planner", "implementer", "tester", "reviewer"];

function resolveAssetUrl(relativeFromHiveRoot: string): string | null {
  return HIVE_SPRITE_URL_MAP[relativeFromHiveRoot] ?? null;
}

/**
 * A character the bundle draws with an idle pose gets its standing frame (idle, south, frame 0,
 * through the stated direction fallback); every other one keeps exactly its legacy PNG.
 */
function characterSprite(id: HiveCharacterId, legacyPath: string | undefined, bundle: SpriteBundle): HiveCharacterSprite | null {
  const legacyUrl = legacyPath ? resolveAssetUrl(legacyPath) : null;
  const character = bundleCharacterFor(id, bundle);
  const idle = character ? resolveAnimation(character, "idle", "south") : null;
  if (character && idle && idle.animation === "idle") {
    const { sheetUrl, frames, mirrored } = idle.direction;
    return {
      kind: "bundle",
      standing: { sheetUrl, rect: frames[0].rect, footAnchor: character.footAnchor, mirrored },
      legacyUrl,
    };
  }
  return legacyPath ? { kind: "legacy", url: legacyUrl } : null;
}

export function resolveSkinSprites(
  skin: HiveSkinId,
  bundle: SpriteBundle = HIVE_SPRITE_BUNDLE,
): HiveCssSpriteUrls {
  const manifest = HIVE_MANIFESTS[skin];
  const agent = {} as Record<HiveCastVariant, string | null>;
  for (const cast of CAST) {
    agent[cast] = resolveAssetUrl(manifest.agents[cast] ?? `${skin}/agents/${cast}.png`);
  }
  const station = {} as Record<HiveStationId, string | null>;
  for (const id of HIVE_STATION_IDS) {
    station[id] = resolveAssetUrl(manifest.stations[id] ?? `${skin}/stations/${id}.png`);
  }
  const character: Partial<Record<HiveCharacterId, HiveCharacterSprite>> = {};
  // Only a skin that declares a named cast draws one; the others draw a worker per role.
  const legacyCast = manifest.legacyCast;
  for (const id of legacyCast ? HIVE_CHARACTER_IDS : []) {
    const sprite = characterSprite(id, legacyCast?.[id], bundle);
    if (sprite) character[id] = sprite;
  }
  return {
    floor: resolveAssetUrl(manifest.floor),
    scenery: manifest.scenery ? resolveAssetUrl(manifest.scenery) : null,
    agent,
    character,
    station,
    artifact: {
      context: resolveAssetUrl(manifest.artifacts.context),
      diff: resolveAssetUrl(manifest.artifacts.diff),
    },
    event: {
      waiting: resolveAssetUrl(manifest.events.waiting),
      error: resolveAssetUrl(manifest.events.error),
    },
  };
}

export function floorBackgroundStyle(
  floorUrl: string | null,
  sceneryUrl?: string | null,
): CSSProperties | undefined {
  if (sceneryUrl) {
    return { ["--hive-scenery-url" as string]: `url(${sceneryUrl})` };
  }
  if (!floorUrl) return undefined;
  return { ["--hive-floor-url" as string]: `url(${floorUrl})` };
}

export function assertAllSkinSpritesResolve(): void {
  for (const skin of HIVE_SKIN_IDS) {
    const sprites = resolveSkinSprites(skin);
    if (!sprites.floor) throw new Error(`missing floor for ${skin}`);
    for (const cast of CAST) {
      if (!sprites.agent[cast]) throw new Error(`missing agent ${skin}/${cast}`);
    }
    for (const id of HIVE_STATION_IDS) {
      if (!sprites.station[id]) throw new Error(`missing station ${skin}/${id}`);
    }
    // A skin need not declare a cast, but anything it does declare must load —
    // otherwise a typo'd path degrades to an invisible agent at runtime.
    for (const [id, sprite] of Object.entries(sprites.character)) {
      if (!sprite || !isDrawable(sprite)) throw new Error(`missing character ${skin}/${id}`);
    }
    if (!sprites.artifact.context || !sprites.artifact.diff) {
      throw new Error(`missing artifacts for ${skin}`);
    }
    if (!sprites.event.waiting || !sprites.event.error) {
      throw new Error(`missing events for ${skin}`);
    }
  }
}
