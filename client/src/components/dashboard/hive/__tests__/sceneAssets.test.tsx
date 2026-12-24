import { Assets, Texture } from "pixi.js";

import { loadSkinTextures } from "../scene/assets";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";

// Loading scene/assets.ts under jest requires it to resolve URLs without
// import.meta.glob (swc→commonjs cannot evaluate it), e.g. through spriteUrlMap.
describe("Pixi scene/assets.ts — failures reported, never white (R4, D11)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  it("returns Texture.EMPTY and records failures when Assets.load rejects", async () => {
    const loadSpy = jest.spyOn(Assets, "load").mockRejectedValue(new Error("404"));
    try {
      const textures = await loadSkinTextures("officeplace");
      // The mock's EMPTY and WHITE are distinct objects, so `toBe` cannot pass
      // on an undefined or white texture.
      expect(Texture.EMPTY).toBeDefined();
      expect(textures.floor).toBe(Texture.EMPTY);
      expect(textures.floor).not.toBe(Texture.WHITE);
      expect(textures.agent.worker).toBe(Texture.EMPTY);
      expect(textures.failures.length).toBeGreaterThan(0);
      // Weakness: `failures` filled but never reported (or vice versa) — the
      // two records must name the same URLs.
      const reported = getSpriteLoadFailures().map((f) => f.url);
      expect(new Set(textures.failures)).toEqual(new Set(reported));
    } finally {
      loadSpy.mockRestore();
    }
  });
});
