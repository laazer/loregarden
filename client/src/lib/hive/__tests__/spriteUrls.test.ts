import fs from "node:fs";
import path from "node:path";

import { assertAllSkinSpritesResolve, resolveSkinSprites } from "../spriteUrls";
import { HIVE_SKIN_IDS } from "../skins";
import { HIVE_CHARACTER_IDS } from "../cast";
import { HIVE_MANIFEST_DATA } from "../manifestData";
import { parseSpriteBundle } from "../spriteBundle/parse";

const EXAMPLE_MANIFEST_PATH = path.resolve(
  __dirname,
  "../spriteBundle/contract/example/manifest.json",
);
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

describe("resolveSkinSprites", () => {
  it("resolves every semantic asset for all skins", () => {
    expect(() => assertAllSkinSpritesResolve()).not.toThrow();
    for (const skin of HIVE_SKIN_IDS) {
      const sprites = resolveSkinSprites(skin);
      expect(sprites.floor).toBeTruthy();
      if (skin === "officeplace") {
        // The office renders from a baked background image; the drawn floor-plan
        // layer is suppressed when scenery is present.
        expect(sprites.scenery).toBeTruthy();
      }
      expect(sprites.agent.implementer).toBeTruthy();
      expect(sprites.station.coding).toBeTruthy();
      expect(sprites.artifact.context).toBeTruthy();
      expect(sprites.event.error).toBeTruthy();
    }
  });

  it("resolves every officeplace character to its legacy URL when the bundle is empty (R6)", () => {
    const sprites = resolveSkinSprites("officeplace");
    for (const id of HIVE_CHARACTER_IDS) {
      expect(sprites.character[id]).toEqual({
        kind: "legacy",
        url: expect.any(String),
      });
    }
  });

  it("uses bundle sprites for matching characters (hero renamed pam) and legacy for the rest (R6)", () => {
    const baseline = resolveSkinSprites("officeplace");
    const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
    raw.characters[0].id = "pam";
    const bundle = parseSpriteBundle(raw, EXAMPLE_URLS);

    const sprites = resolveSkinSprites("officeplace", bundle);
    expect(sprites.character.pam).toMatchObject({
      kind: "bundle",
      standing: {
        sheetUrl: "/assets/hero/canonical.png",
        rect: { x: 0, y: 168, w: 120, h: 168 },
        footAnchor: { x: 60, y: 167 },
        mirrored: false,
      },
      legacyUrl:
        baseline.character.pam?.kind === "legacy" ? baseline.character.pam.url : null,
    });

    for (const id of HIVE_CHARACTER_IDS) {
      if (id === "pam") continue;
      expect(sprites.character[id]).toEqual(baseline.character[id]);
    }
  });
});

describe("officeplace legacyCast manifest", () => {
  it("maps every crew character to its own asset", () => {
    const cast = HIVE_MANIFEST_DATA.officeplace.legacyCast ?? {};
    const paths = Object.values(cast);
    expect(paths).toHaveLength(HIVE_CHARACTER_IDS.length);
    // One sprite per character — a duplicated path means two colleagues would
    // render as the same person on the floor.
    expect(new Set(paths).size).toBe(paths.length);
  });

  it("declares a sprite for every character id", () => {
    const cast = HIVE_MANIFEST_DATA.officeplace.legacyCast ?? {};
    for (const id of HIVE_CHARACTER_IDS) {
      expect(cast[id]).toBeTruthy();
    }
  });
});
