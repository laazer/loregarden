import fs from "node:fs";
import path from "node:path";

import { Assets, Texture } from "pixi.js";

import { loadSkinTextures } from "../scene/assets";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";

const HIVE_COMPONENTS_DIR = path.resolve(__dirname, "..");

function walkSourceFiles(dir: string): string[] {
  const results: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "__tests__") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkSourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(entry.name)) {
      results.push(full);
    }
  }
  return results;
}

describe("Pixi scene/assets.ts — no Texture.WHITE, failures reported (R4, D11)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  it("contains zero occurrences of Texture.WHITE under components/dashboard/hive", () => {
    const offenders: string[] = [];
    for (const file of walkSourceFiles(HIVE_COMPONENTS_DIR)) {
      const text = fs.readFileSync(file, "utf-8");
      if (text.includes("Texture.WHITE")) {
        offenders.push(path.relative(HIVE_COMPONENTS_DIR, file));
      }
    }
    expect(offenders).toEqual([]);
  });

  it("returns Texture.EMPTY and records failures when Assets.load rejects", async () => {
    const loadSpy = jest.spyOn(Assets, "load").mockRejectedValue(new Error("404"));
    try {
      const textures = await loadSkinTextures("officeplace");
      expect(textures.floor).toBe(Texture.EMPTY);
      expect(textures.failures.length).toBeGreaterThan(0);
      expect(getSpriteLoadFailures().length).toBeGreaterThan(0);
    } finally {
      loadSpy.mockRestore();
    }
  });
});
