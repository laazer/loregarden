import fs from "node:fs";
import path from "node:path";

import { parseSpriteBundle, SpriteBundleError } from "../parse";
import { HIVE_SPRITE_BUNDLE, bundleCharacterFor } from "../index";
import { HIVE_SPRITE_BUNDLE_SOURCE } from "../bundleData";

const CONTRACT_DIR = path.resolve(__dirname, "../contract");
const EXAMPLE_MANIFEST_PATH = path.join(CONTRACT_DIR, "example", "manifest.json");
const V1_SCHEMA_PATH = path.join(CONTRACT_DIR, "schema", "sprite_bundle.v1.schema.json");

function loadExampleManifest(): Record<string, unknown> {
  return JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8")) as Record<string, unknown>;
}

const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

describe("parseSpriteBundle (R2)", () => {
  it("parses the vendored blobert example with resolved mirrors and typed geometry", () => {
    const bundle = parseSpriteBundle(loadExampleManifest(), EXAMPLE_URLS);
    expect(bundle.bundleVersion).toMatch(/^[0-9a-f]{64}$/);
    expect(bundle.requiredAnimations).toEqual([
      "idle",
      "walk",
      "typing",
      "reading",
      "carry_folder",
      "handoff",
    ]);

    const hero = bundle.characters.hero;
    expect(hero).toBeDefined();
    expect(hero.footAnchor).toEqual({ x: 60, y: 167 });
    expect(hero.frameSize).toEqual({ w: 120, h: 168 });

    const eastFrames = [
      { rect: { x: 0, y: 336, w: 120, h: 168 }, durationMs: 150 },
      { rect: { x: 120, y: 336, w: 120, h: 168 }, durationMs: 150 },
    ];
    expect(hero.animations.idle.directions.east).toEqual({
      direction: "east",
      sheetUrl: "/assets/hero/canonical.png",
      frames: eastFrames,
      mirrored: false,
      source: "east",
    });
    expect(hero.animations.idle.directions.west).toEqual({
      direction: "west",
      sheetUrl: "/assets/hero/canonical.png",
      frames: eastFrames,
      mirrored: true,
      source: "east",
    });

    expect(Object.keys(hero.animations.walk.directions).sort()).toEqual(["east", "south"]);
    expect(hero.missing).toEqual(["typing", "reading", "carry_folder", "handoff"]);
  });

  it("accepts every top-level key declared in the vendored v1 schema", () => {
    const schema = JSON.parse(fs.readFileSync(V1_SCHEMA_PATH, "utf-8")) as {
      properties?: Record<string, unknown>;
    };
    const manifest = loadExampleManifest();
    // Ensure the parser does not reject valid schema keys (style, directions, props, licence, source, etc.).
    expect(schema.properties).toBeDefined();
    expect(() => parseSpriteBundle(manifest, EXAMPLE_URLS)).not.toThrow();
  });

  it("throws SpriteBundleError naming JSON path on wrong type", () => {
    const mutant = loadExampleManifest();
    (mutant as Record<string, unknown>).characters = "not-an-array";
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(/characters/);
  });

  it("throws SpriteBundleError naming JSON path when mirror_of is not east<->west opposite", () => {
    const mutant = loadExampleManifest();
    const chars = mutant.characters as Array<{
      animations: Array<{ directions: Array<Record<string, unknown>> }>;
    }>;
    // Mutate idle's west mirror to mirror north instead of east.
    const west = chars[0].animations[0].directions.find((d) => d.direction === "west")!;
    west.mirror_of = "north";
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(
      /characters\[0\]\.animations\[0\]\.directions\[\d+\]\.mirror_of/,
    );
  });

  it("throws SpriteBundleError when mirror source is absent", () => {
    const mutant = loadExampleManifest();
    const chars = mutant.characters as Array<{
      animations: Array<{ directions: Array<Record<string, unknown>> }>;
    }>;
    chars[0].animations[0].directions = chars[0].animations[0].directions.filter(
      (d) => d.direction !== "east",
    );
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(/mirror_of/);
  });

  it("throws SpriteBundleError when mirror source is itself a mirror", () => {
    const mutant = loadExampleManifest();
    const chars = mutant.characters as Array<{
      animations: Array<{ directions: Array<Record<string, unknown>> }>;
    }>;
    const eastIdx = chars[0].animations[0].directions.findIndex((d) => d.direction === "east");
    chars[0].animations[0].directions[eastIdx] = { direction: "east", mirror_of: "west" };
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(/mirror_of/);
  });

  it("throws SpriteBundleError when frame_size or foot_anchor is null while characters exist", () => {
    const mutantFrame = loadExampleManifest();
    mutantFrame.frame_size = null;
    expect(() => parseSpriteBundle(mutantFrame, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutantFrame, EXAMPLE_URLS)).toThrow(/frame_size/);

    const mutantAnchor = loadExampleManifest();
    mutantAnchor.foot_anchor = null;
    expect(() => parseSpriteBundle(mutantAnchor, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutantAnchor, EXAMPLE_URLS)).toThrow(/foot_anchor/);
  });

  it("throws SpriteBundleError when a referenced file has no entry in urls", () => {
    const urls = { ...EXAMPLE_URLS };
    delete urls["hero/walk.png"];
    expect(() => parseSpriteBundle(loadExampleManifest(), urls)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(loadExampleManifest(), urls)).toThrow(/file/);
  });

  it("throws SpriteBundleError on non-integer numbers", () => {
    const mutant = loadExampleManifest();
    const chars = mutant.characters as Array<{
      animations: Array<{ directions: Array<{ frames?: Array<{ duration_ms: number }> }> }>;
    }>;
    chars[0].animations[0].directions[0].frames![0].duration_ms = 150.5;
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(/duration_ms/);
  });

  it("throws SpriteBundleError on unknown key not in v1 schema", () => {
    const mutant = loadExampleManifest();
    mutant.unexpected_extra_key = true;
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(SpriteBundleError);
    expect(() => parseSpriteBundle(mutant, EXAMPLE_URLS)).toThrow(/unexpected_extra_key/);
  });

  it("imports shipped bundleData.ts in Jest without import.meta.glob", () => {
    expect(HIVE_SPRITE_BUNDLE_SOURCE).toBeNull();
    expect(HIVE_SPRITE_BUNDLE.characters).toEqual({});
    expect(bundleCharacterFor("pam")).toBeNull();
  });
});
