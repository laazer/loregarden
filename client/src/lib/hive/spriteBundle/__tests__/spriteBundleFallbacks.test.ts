import fs from "node:fs";
import path from "node:path";

import { parseSpriteBundle } from "../parse";
import { ANIMATION_FALLBACK, listSpriteFallbacks, resolveAnimation } from "../fallback";
import { HIVE_SPRITE_BUNDLE } from "../index";

const EXAMPLE_MANIFEST_PATH = path.resolve(__dirname, "../contract/example/manifest.json");
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

function loadExampleBundle() {
  const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
  return parseSpriteBundle(raw, EXAMPLE_URLS);
}

describe("spriteBundle fallback resolution (R3)", () => {
  it("maps every non-idle animation to idle in ANIMATION_FALLBACK", () => {
    expect(ANIMATION_FALLBACK).toEqual({
      walk: "idle",
      typing: "idle",
      reading: "idle",
      carry_folder: "idle",
      handoff: "idle",
    });
  });

  it("resolves present animations without substitution and missing directions via mirror then south", () => {
    const bundle = loadExampleBundle();
    const hero = bundle.characters.hero;

    // Present directly
    const idleSouth = resolveAnimation(hero, "idle", "south");
    expect(idleSouth?.substituted).toBeNull();
    expect(idleSouth?.animation).toBe("idle");
    expect(idleSouth?.direction.direction).toBe("south");

    // Walk west -> mirror of east
    const walkWest = resolveAnimation(hero, "walk", "west");
    expect(walkWest?.animation).toBe("walk");
    expect(walkWest?.direction.mirrored).toBe(true);
    expect(walkWest?.direction.source).toBe("east");
    expect(walkWest?.substituted).toEqual({ direction: "mirror of east" });

    // Walk north -> south
    const walkNorth = resolveAnimation(hero, "walk", "north");
    expect(walkNorth?.animation).toBe("walk");
    expect(walkNorth?.direction.direction).toBe("south");
    expect(walkNorth?.substituted).toEqual({ direction: "south" });

    // Missing animation typing -> idle
    const typingEast = resolveAnimation(hero, "typing", "east");
    expect(typingEast?.animation).toBe("idle");
    expect(typingEast?.direction.direction).toBe("east");
    expect(typingEast?.substituted).toEqual({ animation: "idle" });
  });

  it("lists exact substitutions for the vendored example in requiredAnimations then N,E,S,W order", () => {
    const bundle = loadExampleBundle();
    const groups = listSpriteFallbacks(bundle);

    expect(groups).toEqual([
      {
        characterId: "hero",
        substitutions: [
          { animation: "walk", direction: "north", drawnAs: "south" },
          { animation: "walk", direction: "west", drawnAs: "mirror of east" },
          { animation: "typing", direction: "north", drawnAs: "idle (north)" },
          { animation: "typing", direction: "east", drawnAs: "idle (east)" },
          { animation: "typing", direction: "south", drawnAs: "idle (south)" },
          { animation: "typing", direction: "west", drawnAs: "idle (west)" },
          { animation: "reading", direction: "north", drawnAs: "idle (north)" },
          { animation: "reading", direction: "east", drawnAs: "idle (east)" },
          { animation: "reading", direction: "south", drawnAs: "idle (south)" },
          { animation: "reading", direction: "west", drawnAs: "idle (west)" },
          { animation: "carry_folder", direction: "north", drawnAs: "idle (north)" },
          { animation: "carry_folder", direction: "east", drawnAs: "idle (east)" },
          { animation: "carry_folder", direction: "south", drawnAs: "idle (south)" },
          { animation: "carry_folder", direction: "west", drawnAs: "idle (west)" },
          { animation: "handoff", direction: "north", drawnAs: "idle (north)" },
          { animation: "handoff", direction: "east", drawnAs: "idle (east)" },
          { animation: "handoff", direction: "south", drawnAs: "idle (south)" },
          { animation: "handoff", direction: "west", drawnAs: "idle (west)" },
        ],
      },
    ]);
  });

  it("verifies every substitution in the shipped HIVE_SPRITE_BUNDLE resolves to a real animation+direction", () => {
    const groups = listSpriteFallbacks(HIVE_SPRITE_BUNDLE);
    for (const group of groups) {
      const character = HIVE_SPRITE_BUNDLE.characters[group.characterId];
      expect(character).toBeDefined();
      for (const sub of group.substitutions) {
        const resolved = resolveAnimation(character, sub.animation, sub.direction);
        expect(resolved).not.toBeNull();
        expect(character.animations[resolved!.animation]).toBeDefined();
      }
    }
  });
});
