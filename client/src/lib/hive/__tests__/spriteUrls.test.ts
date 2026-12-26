import fs from "node:fs";
import path from "node:path";

import {
  assertAllSkinSpritesResolve,
  resolveSkinSprites,
  withGenericFallback,
} from "../spriteUrls";
import { HIVE_SKIN_IDS } from "../skins";
import { HIVE_CHARACTER_IDS } from "../cast";
import { HIVE_MANIFEST_DATA, type HiveManifestJson } from "../manifestData";
import { parseSpriteBundle } from "../spriteBundle/parse";
import type { SpriteBundle } from "../spriteBundle/types";

const EXAMPLE_MANIFEST_PATH = path.resolve(
  __dirname,
  "../spriteBundle/contract/example/manifest.json",
);
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

/** The vendored example bundle, with its single character renamed to one of ours. */
function bundleCovering(characterId: string): SpriteBundle {
  const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
  raw.characters[0].id = characterId;
  return parseSpriteBundle(raw, EXAMPLE_URLS);
}

/** The same bundle with `idle` stripped, leaving only the `walk` animation. */
function bundleCoveringWithoutIdle(characterId: string): SpriteBundle {
  const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
  raw.characters[0].id = characterId;
  raw.characters[0].animations = raw.characters[0].animations.filter(
    (a: { name: string }) => a.name !== "idle",
  );
  return parseSpriteBundle(raw, EXAMPLE_URLS);
}

/**
 * `hasNamedCast` is the manifest flag this ticket adds (spec R3). Read through a narrow
 * accessor rather than the type, so this file type-checks both before the field exists and
 * after — the assertion is on the value either way, and `undefined` fails it.
 */
function hasNamedCast(manifest: HiveManifestJson): boolean | undefined {
  return (manifest as { hasNamedCast?: boolean }).hasNamedCast;
}

const OTHER_SKINS = HIVE_SKIN_IDS.filter((skin) => skin !== "officeplace");

describe("resolveSkinSprites — officeplace declares only scenery and role portraits (C3, R3)", () => {
  it("resolves no floor, station, artifact or event, and keeps the scenery background", () => {
    const sprites = resolveSkinSprites("officeplace");
    // floor.png, stations/, artifacts/ and events/ are deleted; the skin renders from
    // floor-bg.png as scenery, which HiveCssFloor already treats as the floor.
    expect(sprites.floor).toBeNull();
    expect(sprites.scenery).toBeTruthy();
    expect(Object.values(sprites.station)).toEqual([null, null, null, null, null]);
    expect(sprites.artifact).toEqual({ context: null, diff: null });
    expect(sprites.event).toEqual({ waiting: null, error: null });
  });

  it("still resolves all five role portraits, which are MIT and stay", () => {
    const sprites = resolveSkinSprites("officeplace");
    for (const cast of ["worker", "planner", "implementer", "tester", "reviewer"] as const) {
      expect(sprites.agent[cast]).toBeTruthy();
    }
  });

  it("leaves every other skin's groups fully resolved", () => {
    // The change is scoped to officeplace. A `floor?: string` that quietly stopped
    // resolving declared floors would pass the officeplace cases above on its own.
    for (const skin of OTHER_SKINS) {
      const sprites = resolveSkinSprites(skin);
      expect(sprites.floor).toBeTruthy();
      expect(sprites.station.coding).toBeTruthy();
      expect(sprites.artifact.context).toBeTruthy();
      expect(sprites.artifact.diff).toBeTruthy();
      expect(sprites.event.waiting).toBeTruthy();
      expect(sprites.event.error).toBeTruthy();
    }
  });

  it("resolves every declared asset for every skin without throwing", () => {
    expect(() => assertAllSkinSpritesResolve()).not.toThrow();
  });

  // Weakness this kills: making assertAllSkinSpritesResolve "declaration-aware" by making
  // it assert nothing. A declared path that resolves to no URL must still throw, or a
  // typo'd manifest entry degrades to an invisible agent at runtime with no check in between.
  it("still throws when a DECLARED path resolves to no URL", () => {
    const manifest = HIVE_MANIFEST_DATA.runeplace;
    const original = manifest.agents.worker;
    manifest.agents.worker = "runeplace/agents/does-not-exist.png";
    try {
      expect(() => assertAllSkinSpritesResolve()).toThrow();
    } finally {
      manifest.agents.worker = original;
    }
    expect(() => assertAllSkinSpritesResolve()).not.toThrow();
  });
});

describe("hasNamedCast gates the named cast, not legacyCast (C11, R3)", () => {
  it("declares hasNamedCast on officeplace and no legacyCast anywhere", () => {
    expect(hasNamedCast(HIVE_MANIFEST_DATA.officeplace)).toBe(true);
    for (const skin of HIVE_SKIN_IDS) {
      expect(HIVE_MANIFEST_DATA[skin].legacyCast).toBeUndefined();
    }
  });

  it("declares hasNamedCast on no other skin", () => {
    // Officeplace is the only skin that staffs stations with a cast (cast.ts
    // crewForStation). A flag defaulted to true everywhere would make the panel's D6
    // sentence wrong on three skins at once.
    for (const skin of OTHER_SKINS) {
      expect(Boolean(hasNamedCast(HIVE_MANIFEST_DATA[skin]))).toBe(false);
    }
  });

  it("leaves sprites.character empty under the shipped (empty) bundle", () => {
    // Nothing is left to draw a named character from: the 13 cast PNGs are gone and
    // HIVE_SPRITE_BUNDLE_SOURCE is still null. Bodies fall through to role portraits.
    const sprites = resolveSkinSprites("officeplace");
    expect(Object.keys(sprites.character)).toEqual([]);
  });

  /**
   * THE TRAP, and the reason C11 exists. `spriteUrls.ts:89` gates the whole named-cast
   * loop on `legacyCast` being present. Dropping `legacyCast` without adding
   * `hasNamedCast` leaves that loop permanently empty, so when blob-sprite-studio-227's
   * bundle lands it is never consulted and draws nothing — and the regression is
   * invisible, because withGenericFallback paints role portraits either way.
   */
  it("returns a bundle sprite for every character the bundle covers, with no legacyCast", () => {
    const covered = "pam";
    const bundle = bundleCovering(covered);
    expect(Object.keys(bundle.characters)).toContain(covered);

    const sprites = resolveSkinSprites("officeplace", bundle);

    expect(sprites.character[covered]).toMatchObject({
      kind: "bundle",
      standing: {
        sheetUrl: "/assets/hero/canonical.png",
        rect: { x: 0, y: 168, w: 120, h: 168 },
        footAnchor: { x: 60, y: 167 },
        mirrored: false,
      },
      // No legacy PNG is left to fall back to.
      legacyUrl: null,
    });
  });

  it("covers every character the bundle covers, not just the first", () => {
    // An implementation that resolved only `bundle.characters[0]`, or broke out of the
    // loop on the first hit, passes the single-character case above.
    for (const id of ["cobel", "mark", "burt"] as const) {
      const sprites = resolveSkinSprites("officeplace", bundleCovering(id));
      expect(sprites.character[id]).toMatchObject({ kind: "bundle" });
      for (const other of HIVE_CHARACTER_IDS) {
        if (other === id) continue;
        expect(sprites.character[other]).toBeUndefined();
      }
    }
  });

  it("returns a bundle sprite for a covered character whose bundle has no idle pose", () => {
    // C11 says "every character that bundle covers", and `walk` is a required animation a
    // bundle may ship without `idle`: ANIMATION_FALLBACK (spriteBundle/fallback.ts) maps
    // walk/typing/reading/carry_folder/handoff -> idle and gives `idle` no fallback of its
    // own, and sprite_bundle.v1.schema.json requires no animation by name. characterSprite
    // then takes its `legacyPath ? legacy : null` tail, and with the 13 cast PNGs deleted
    // that is null — so resolveSkinSprites drops the character entirely and the floor
    // paints a generic role portrait. Exactly the silent "the bundle landed and drew
    // nothing" regression C11 exists to prevent, for the half hasNamedCast did not cover.
    const covered = "pam";
    const bundle = bundleCoveringWithoutIdle(covered);
    expect(Object.keys(bundle.characters)).toContain(covered);
    expect(bundle.characters[covered].animations.idle).toBeUndefined();

    const sprites = resolveSkinSprites("officeplace", bundle);

    expect(sprites.character[covered]).toBeDefined();
    expect(sprites.character[covered]).toMatchObject({ kind: "bundle" });
  });

  it("draws no named cast for a skin that declares none, even with a covering bundle", () => {
    // The flag must gate, not decorate: runeplace has no cast, so a bundle that happens
    // to carry "pam" must not put her on the runeplace floor.
    const sprites = resolveSkinSprites("runeplace", bundleCovering("pam"));
    expect(Object.keys(sprites.character)).toEqual([]);
  });
});

describe("withGenericFallback is the documented fallback (C9, D4)", () => {
  it("hands back the skin's role portrait when the character has no sprite", () => {
    const sprites = resolveSkinSprites("officeplace");
    for (const id of HIVE_CHARACTER_IDS) {
      const resolved = withGenericFallback(sprites.character[id], sprites.agent.tester);
      expect(resolved).toEqual({ kind: "legacy", url: sprites.agent.tester });
      expect(resolved.kind === "legacy" ? resolved.url : null).toBeTruthy();
    }
  });

  it("keeps the bundle pose and backs it with the role portrait once a bundle lands", () => {
    const sprites = resolveSkinSprites("officeplace", bundleCovering("pam"));
    const resolved = withGenericFallback(sprites.character.pam, sprites.agent.worker);
    expect(resolved.kind).toBe("bundle");
    // The generic portrait becomes the legacy backstop, so a failed sheet still draws
    // something rather than initials.
    expect(resolved.kind === "bundle" ? resolved.legacyUrl : null).toBe(sprites.agent.worker);
  });
});
