import { Assets, Texture } from "pixi.js";

import { loadSkinTextures } from "../scene/assets";
import { HIVE_MANIFEST_DATA } from "../../../../lib/hive/manifestData";
import { HIVE_STATION_IDS } from "../../../../lib/hive/skins";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";

/**
 * lg-hive-office-2786 R6 / D7 — an asset the manifest does not DECLARE is not a failure.
 *
 * `loadTexture` calls `reportSpriteLoadFailure(rel, rel)` whenever a path resolves to no
 * URL. Once officeplace stops declaring a floor, stations, artifacts and events, keeping
 * today's per-key path guess (`manifest.stations[id] ?? "<skin>/stations/<id>.png"`) for an
 * undeclared group would both invent a path that no longer exists AND fire D7's failure —
 * a "Hive sprite failed to load" toast every time the (currently unmounted) Pixi renderer
 * loads a skin. Guess only inside a group the manifest declares.
 *
 * Its own file, not a second describe in `sceneAssets.test.tsx`: `loadSkinTextures`
 * memoizes per skin for the life of the module, and that file's case already caches
 * officeplace with failures in it. One file per cache state is cheaper and clearer than
 * `jest.isolateModules`, which would hand back a fresh `spriteLoadFailures` module too and
 * make the reported-failures assertions read an empty store that nothing writes.
 */
describe("Pixi scene/assets.ts — an undeclared group is Texture.EMPTY, not a failure (R6, D7)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  it("records and reports nothing for officeplace's undeclared floor, stations, artifacts and events", async () => {
    const loadSpy = jest.spyOn(Assets, "load").mockResolvedValue(Texture.WHITE as never);
    try {
      const textures = await loadSkinTextures("officeplace");

      // Nothing failed, because nothing was asked for: the groups are not declared.
      expect(textures.failures).toEqual([]);
      expect(getSpriteLoadFailures()).toEqual([]);

      // An undeclared group draws as nothing rather than as white.
      expect(textures.floor).toBe(Texture.EMPTY);
      for (const station of HIVE_STATION_IDS) {
        expect(textures.station[station]).toBe(Texture.EMPTY);
      }
      expect(textures.artifact.context).toBe(Texture.EMPTY);
      expect(textures.artifact.diff).toBe(Texture.EMPTY);
      expect(textures.event.waiting).toBe(Texture.EMPTY);
      expect(textures.event.error).toBe(Texture.EMPTY);

      // The five role portraits ARE declared, so they are loaded for real — and they are
      // the ONLY thing loaded. A guessed path would show up here as a sixth request.
      expect(textures.agent.worker).not.toBe(Texture.EMPTY);
      expect(loadSpy.mock.calls).toHaveLength(5);
    } finally {
      loadSpy.mockRestore();
    }
  });

  it("still reports a DECLARED path that resolves to no URL", async () => {
    // Weakness this kills: silencing the failure for every group instead of only the
    // undeclared ones. A typo'd manifest entry must still be reported, or it degrades to
    // an invisible sprite with nothing anywhere saying why.
    //
    // Asserted on runeplace, which declares every group and which the case above has not
    // pulled into the per-skin texture cache.
    const loadSpy = jest.spyOn(Assets, "load").mockResolvedValue(Texture.WHITE as never);
    const manifest = HIVE_MANIFEST_DATA.runeplace;
    const original = manifest.agents.worker;
    manifest.agents.worker = "runeplace/agents/does-not-exist.png";
    try {
      const textures = await loadSkinTextures("runeplace");
      expect(textures.failures).toEqual(["runeplace/agents/does-not-exist.png"]);
      expect(getSpriteLoadFailures().map((f) => f.url)).toEqual([
        "runeplace/agents/does-not-exist.png",
      ]);
      expect(textures.agent.worker).toBe(Texture.EMPTY);
      // Every other declared path in that skin still loaded.
      expect(textures.floor).not.toBe(Texture.EMPTY);
    } finally {
      manifest.agents.worker = original;
      loadSpy.mockRestore();
    }
  });
});
