// kept-for: lg-hive-office-3496 - Pixi renderer unmounted since HiveFloorScene was deleted; removal is that ticket
import { Assets, Texture } from "pixi.js";

import type { HiveCastVariant } from "../../../../lib/hive/roleMap";
import type { HiveArtifactKind, HiveEventKind, HiveSkinId, HiveStationId } from "../../../../lib/hive/skins";
import { HIVE_STATION_IDS } from "../../../../lib/hive/skins";
import { HIVE_MANIFESTS } from "../../../../lib/hive/manifests";
import { reportSpriteLoadFailure } from "../../../../lib/hive/spriteLoadFailures";
import { HIVE_SPRITE_URL_MAP } from "../../../../lib/hive/spriteUrlMap";

export interface HiveSkinTextures {
  floor: Texture;
  agent: Record<HiveCastVariant, Texture>;
  station: Record<HiveStationId, Texture>;
  artifact: Record<HiveArtifactKind, Texture>;
  event: Record<HiveEventKind, Texture>;
  /** URLs that failed to load, or the asset path when it resolved to no URL at all. */
  failures: string[];
}

const CAST: HiveCastVariant[] = ["worker", "planner", "implementer", "tester", "reviewer"];

const textureCache = new Map<HiveSkinId, HiveSkinTextures>();
const textureInflight = new Map<HiveSkinId, Promise<HiveSkinTextures>>();

/** A texture that failed is EMPTY (drawn as nothing), recorded and reported, never WHITE. */
async function loadTexture(rel: string, failures: string[]): Promise<Texture> {
  const url = HIVE_SPRITE_URL_MAP[rel];
  if (!url) {
    failures.push(rel);
    reportSpriteLoadFailure(rel, rel);
    return Texture.EMPTY;
  }
  try {
    return await Assets.load<Texture>(url);
  } catch (err) {
    console.warn(`Hive sprite ${rel} failed to load from ${url}`, err);
    failures.push(url);
    reportSpriteLoadFailure(rel, url);
    return Texture.EMPTY;
  }
}

async function loadSkinTexturesUncached(skin: HiveSkinId): Promise<HiveSkinTextures> {
  const manifest = HIVE_MANIFESTS[skin];
  const failures: string[] = [];
  const load = (rel: string) => loadTexture(rel, failures);
  const agentEntries = await Promise.all(
    CAST.map(async (cast) => {
      const rel = manifest.agents[cast] ?? `${skin}/agents/${cast}.png`;
      return [cast, await load(rel)] as const;
    }),
  );
  const stationEntries = await Promise.all(
    HIVE_STATION_IDS.map(async (id) => {
      const rel = manifest.stations[id] ?? `${skin}/stations/${id}.png`;
      return [id, await load(rel)] as const;
    }),
  );

  return {
    floor: await load(manifest.floor),
    agent: Object.fromEntries(agentEntries) as Record<HiveCastVariant, Texture>,
    station: Object.fromEntries(stationEntries) as Record<HiveStationId, Texture>,
    artifact: {
      context: await load(manifest.artifacts.context),
      diff: await load(manifest.artifacts.diff),
    },
    event: {
      waiting: await load(manifest.events.waiting),
      error: await load(manifest.events.error),
    },
    failures,
  };
}

export async function loadSkinTextures(skin: HiveSkinId): Promise<HiveSkinTextures> {
  const cached = textureCache.get(skin);
  if (cached) return cached;
  const inflight = textureInflight.get(skin);
  if (inflight) return inflight;
  const promise = loadSkinTexturesUncached(skin).then((textures) => {
    textureCache.set(skin, textures);
    textureInflight.delete(skin);
    return textures;
  });
  textureInflight.set(skin, promise);
  return promise;
}
