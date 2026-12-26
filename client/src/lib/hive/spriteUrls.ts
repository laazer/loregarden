import type { CSSProperties } from "react";

import type { HiveCharacterId } from "./cast";
import { HIVE_CHARACTER_IDS } from "./cast";
import type { HiveCastVariant } from "./roleMap";
import type { HiveArtifactKind, HiveEventKind, HiveSkinId, HiveStationId } from "./skins";
import { HIVE_SKIN_IDS, HIVE_STATION_IDS } from "./skins";
import { HIVE_MANIFESTS } from "./manifests";
import { HIVE_SPRITE_URL_MAP } from "./spriteUrlMap";
import { HIVE_SPRITE_BUNDLE, bundleCharacterFor } from "./spriteBundle";
import { resolveStandingPose } from "./spriteBundle/fallback";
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
  /** This skin staffs its stations with named characters (manifest `hasNamedCast`). */
  hasNamedCast: boolean;
  agent: Record<HiveCastVariant, string | null>;
  /** Named cast, empty for skins that draw a single generic worker per role. */
  character: Partial<Record<HiveCharacterId, HiveCharacterSprite>>;
  station: Record<HiveStationId, string | null>;
  artifact: Record<HiveArtifactKind, string | null>;
  event: Record<HiveEventKind, string | null>;
}

const CAST: HiveCastVariant[] = ["worker", "planner", "implementer", "tester", "reviewer"];

function resolveAssetUrl(relativeFromHiveRoot: string | undefined): string | null {
  if (!relativeFromHiveRoot) return null;
  return HIVE_SPRITE_URL_MAP[relativeFromHiveRoot] ?? null;
}

/**
 * A key inside a group the manifest declares, falling back to the conventional path so a
 * manifest need not spell out every file. A group the manifest does NOT declare resolves to
 * null for every key: guessing a path there would invent a reference to a file that was
 * deleted with the group (spec R3/R5).
 */
function resolveDeclared(
  group: Record<string, string> | undefined,
  conventionalPath: string,
  key: string,
): string | null {
  if (!group) return null;
  return resolveAssetUrl(group[key] ?? conventionalPath);
}

/**
 * A character the bundle covers gets its standing frame (`resolveStandingPose`: idle south
 * frame 0 where the bundle ships idle, else its first drawable animation); every other one
 * keeps exactly its legacy PNG.
 *
 * The pose is NOT required to be `idle`. A bundle may ship walk-only — the schema requires
 * no animation by name — and with the 13 legacy cast PNGs deleted, dropping such a
 * character here would leave it off the floor entirely, drawn as a generic role portrait
 * with nothing reporting it (lg-hive-office-2786).
 */
function characterSprite(id: HiveCharacterId, legacyPath: string | undefined, bundle: SpriteBundle): HiveCharacterSprite | null {
  const legacyUrl = legacyPath ? resolveAssetUrl(legacyPath) : null;
  const character = bundleCharacterFor(id, bundle);
  const standing = character ? resolveStandingPose(character, bundle.requiredAnimations) : null;
  if (character && standing) {
    const { sheetUrl, frames, mirrored } = standing.direction;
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
    station[id] = resolveDeclared(manifest.stations, `${skin}/stations/${id}.png`, id);
  }
  const character: Partial<Record<HiveCharacterId, HiveCharacterSprite>> = {};
  // Only a skin that declares a named cast draws one; the others draw a worker per role.
  // Gated on `hasNamedCast`, not on `legacyCast`: officeplace has a named cast and no
  // legacy PNGs left, and gating on the PNGs would make a landed bundle draw nothing.
  const hasNamedCast = Boolean(manifest.hasNamedCast);
  for (const id of hasNamedCast ? HIVE_CHARACTER_IDS : []) {
    const sprite = characterSprite(id, manifest.legacyCast?.[id], bundle);
    if (sprite) character[id] = sprite;
  }
  return {
    floor: resolveAssetUrl(manifest.floor),
    scenery: resolveAssetUrl(manifest.scenery),
    hasNamedCast,
    agent,
    character,
    station,
    artifact: {
      context: resolveDeclared(manifest.artifacts, `${skin}/artifacts/context.png`, "context"),
      diff: resolveDeclared(manifest.artifacts, `${skin}/artifacts/diff.png`, "diff"),
    },
    event: {
      waiting: resolveDeclared(manifest.events, `${skin}/events/waiting.png`, "waiting"),
      error: resolveDeclared(manifest.events, `${skin}/events/error.png`, "error"),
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

/**
 * Every path a manifest DECLARES must resolve. A group a skin omits is not checked — that
 * is a decision the manifest makes, not a typo — but a declared path that resolves to no
 * URL would degrade to an invisible sprite at runtime with nothing saying why.
 */
export function assertAllSkinSpritesResolve(): void {
  for (const skin of HIVE_SKIN_IDS) {
    const manifest = HIVE_MANIFESTS[skin];
    const sprites = resolveSkinSprites(skin);
    // Something has to be under the agents, whether drawn floor plan or baked scenery.
    if (!sprites.floor && !sprites.scenery) throw new Error(`missing floor and scenery for ${skin}`);
    if (manifest.floor && !sprites.floor) throw new Error(`missing floor for ${skin}`);
    if (manifest.scenery && !sprites.scenery) throw new Error(`missing scenery for ${skin}`);
    for (const cast of CAST) {
      if (!sprites.agent[cast]) throw new Error(`missing agent ${skin}/${cast}`);
    }
    if (manifest.stations) {
      for (const id of HIVE_STATION_IDS) {
        if (!sprites.station[id]) throw new Error(`missing station ${skin}/${id}`);
      }
    }
    // A skin need not declare a cast, but anything it does declare must load —
    // otherwise a typo'd path degrades to an invisible agent at runtime.
    for (const [id, sprite] of Object.entries(sprites.character)) {
      if (!sprite || !isDrawable(sprite)) throw new Error(`missing character ${skin}/${id}`);
    }
    if (manifest.artifacts && (!sprites.artifact.context || !sprites.artifact.diff)) {
      throw new Error(`missing artifacts for ${skin}`);
    }
    if (manifest.events && (!sprites.event.waiting || !sprites.event.error)) {
      throw new Error(`missing events for ${skin}`);
    }
  }
}
