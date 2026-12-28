import schema from "./contract/schema/sprite_bundle.v1.schema.json";
import type {
  BundleAnimation,
  BundleCharacterSprites,
  HiveDirection,
  ResolvedDirection,
  SpriteBundle,
  SpriteFrame,
  SpritePoint,
  SpriteRect,
  SpriteSize,
} from "./types";

/** A structurally invalid manifest; the message names the offending JSON path. */
export class SpriteBundleError extends Error {
  readonly path: string;

  constructor(path: string, message: string) {
    super(`${path}: ${message}`);
    this.name = "SpriteBundleError";
    this.path = path;
  }
}

type JsonObject = Record<string, unknown>;
type SchemaObject = { properties: Record<string, unknown>; required: readonly string[] };
type SchemaDef = keyof typeof schema.$defs;

const DIRECTIONS: readonly HiveDirection[] = ["north", "east", "south", "west"];
const MIRROR_PAIR: Partial<Record<HiveDirection, HiveDirection>> = { east: "west", west: "east" };

function child(path: string, key: string | number): string {
  if (typeof key === "number") return `${path}[${key}]`;
  return path ? `${path}.${key}` : key;
}

function shapeOf(def: SchemaDef | null): SchemaObject {
  return def === null ? schema : schema.$defs[def];
}

/** An object whose keys are exactly what the vendored v1 schema allows and requires there. */
function object(value: unknown, path: string, def: SchemaDef | null): JsonObject {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new SpriteBundleError(path || "(root)", "expected an object");
  }
  const shape = shapeOf(def);
  const record = value as JsonObject;
  for (const key of Object.keys(record)) {
    if (!(key in shape.properties)) {
      throw new SpriteBundleError(child(path, key), "key is not in the v1 schema");
    }
  }
  for (const key of shape.required) {
    if (!(key in record)) throw new SpriteBundleError(child(path, key), "required key is missing");
  }
  return record;
}

function array(value: unknown, path: string): unknown[] {
  if (!Array.isArray(value)) throw new SpriteBundleError(path, "expected an array");
  return value;
}

function string(value: unknown, path: string, pattern?: RegExp): string {
  if (typeof value !== "string") throw new SpriteBundleError(path, "expected a string");
  if (pattern && !pattern.test(value)) {
    throw new SpriteBundleError(path, `"${value}" does not match ${pattern.source}`);
  }
  return value;
}

function integer(value: unknown, path: string, min: number, max = Number.MAX_SAFE_INTEGER): number {
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new SpriteBundleError(path, "expected an integer");
  }
  if (value < min || value > max) throw new SpriteBundleError(path, `${value} is outside ${min}..${max}`);
  return value;
}

function boolean(value: unknown, path: string): boolean {
  if (typeof value !== "boolean") throw new SpriteBundleError(path, "expected a boolean");
  return value;
}

function direction(value: unknown, path: string): HiveDirection {
  const name = string(value, path);
  if (!(DIRECTIONS as readonly string[]).includes(name)) {
    throw new SpriteBundleError(path, `"${name}" is not a direction`);
  }
  return name as HiveDirection;
}

function strings(value: unknown, path: string): string[] {
  return array(value, path).map((item, i) => string(item, child(path, i)));
}

const NAME = /^[a-z][a-z0-9_]{0,31}$/;
const FILE = /^[a-z][a-z0-9_]{0,31}\/[a-z][a-z0-9_]{0,31}\.png$/;
const SHA256 = /^[0-9a-f]{64}$/;
const VERSION = /^v[0-9]{4}$/;

function parseRect(value: unknown, path: string): SpriteRect {
  const o = object(value, path, "BundleRect");
  return {
    x: integer(o.x, child(path, "x"), 0),
    y: integer(o.y, child(path, "y"), 0),
    w: integer(o.w, child(path, "w"), 1),
    h: integer(o.h, child(path, "h"), 1),
  };
}

function parseSize(value: unknown, path: string): SpriteSize {
  const o = object(value, path, "BundleSize");
  return { w: integer(o.w, child(path, "w"), 1, 512), h: integer(o.h, child(path, "h"), 1, 512) };
}

function parsePoint(value: unknown, path: string): SpritePoint {
  const o = object(value, path, "BundlePoint");
  return { x: integer(o.x, child(path, "x"), 0), y: integer(o.y, child(path, "y"), 0) };
}

function parseFrames(value: unknown, path: string): SpriteFrame[] {
  const frames = array(value, path).map((item, i) => {
    const at = child(path, i);
    const o = object(item, at, "BundleFrame");
    return { rect: parseRect(o.rect, child(at, "rect")), durationMs: integer(o.duration_ms, child(at, "duration_ms"), 20, 2000) };
  });
  if (frames.length === 0) throw new SpriteBundleError(path, "needs at least one frame");
  return frames;
}

function fileUrl(value: unknown, path: string, urls: Record<string, string>): string {
  const file = string(value, path, FILE);
  const url = urls[file];
  if (!url) throw new SpriteBundleError(path, `no URL for file "${file}"`);
  return url;
}

type DirectionEntry =
  | { kind: "drawn"; resolved: ResolvedDirection; file: string }
  | { kind: "mirror"; direction: HiveDirection; mirrorOf: HiveDirection; path: string };

function parseDirectionEntry(value: unknown, path: string, urls: Record<string, string>): DirectionEntry {
  const isMirror = typeof value === "object" && value !== null && "mirror_of" in value;
  const o = object(value, path, isMirror ? "BundleMirroredDirection" : "BundleDrawnDirection");
  const name = direction(o.direction, child(path, "direction"));
  if (isMirror) {
    return { kind: "mirror", direction: name, mirrorOf: direction(o.mirror_of, child(path, "mirror_of")), path };
  }
  const sheetUrl = fileUrl(o.file, child(path, "file"), urls);
  const frames = parseFrames(o.frames, child(path, "frames"));
  return {
    kind: "drawn",
    file: o.file as string,
    resolved: { direction: name, sheetUrl, frames, mirrored: false, source: name },
  };
}

function resolveMirror(
  entry: Extract<DirectionEntry, { kind: "mirror" }>,
  byDirection: Map<HiveDirection, DirectionEntry>,
): ResolvedDirection {
  const at = child(entry.path, "mirror_of");
  if (MIRROR_PAIR[entry.direction] !== entry.mirrorOf) {
    throw new SpriteBundleError(at, `${entry.direction} can only mirror ${MIRROR_PAIR[entry.direction] ?? "nothing"}`);
  }
  const source = byDirection.get(entry.mirrorOf);
  if (!source) throw new SpriteBundleError(at, `mirror source ${entry.mirrorOf} is not drawn`);
  if (source.kind === "mirror") throw new SpriteBundleError(at, `mirror source ${entry.mirrorOf} is itself a mirror`);
  return { ...source.resolved, direction: entry.direction, mirrored: true, source: entry.mirrorOf };
}

function parseAnimation(
  value: unknown,
  path: string,
  urls: Record<string, string>,
  sheetFiles: Set<string>,
): BundleAnimation {
  const o = object(value, path, "BundleAnimation");
  const byDirection = new Map<HiveDirection, DirectionEntry>();
  array(o.directions, child(path, "directions")).forEach((item, i) => {
    const at = child(child(path, "directions"), i);
    const entry = parseDirectionEntry(item, at, urls);
    const name = entry.kind === "drawn" ? entry.resolved.direction : entry.direction;
    if (byDirection.has(name)) throw new SpriteBundleError(at, `direction ${name} is listed twice`);
    byDirection.set(name, entry);
  });
  const directions: Partial<Record<HiveDirection, ResolvedDirection>> = {};
  for (const [name, entry] of byDirection) {
    if (entry.kind === "drawn") sheetFiles.add(entry.file);
    directions[name] = entry.kind === "drawn" ? entry.resolved : resolveMirror(entry, byDirection);
  }
  return { name: string(o.name, child(path, "name"), NAME), loop: boolean(o.loop, child(path, "loop")), directions };
}

interface CharacterGeometry {
  footAnchor: SpritePoint;
  frameSize: SpriteSize;
}

function parseCharacter(
  value: unknown,
  path: string,
  geometry: CharacterGeometry,
  urls: Record<string, string>,
): BundleCharacterSprites {
  const o = object(value, path, "BundleCharacter");
  string(o.licence, child(path, "licence"));
  string(o.source, child(path, "source"));
  const sheetFiles = new Set<string>();
  const animations: Record<string, BundleAnimation> = {};
  array(o.animations, child(path, "animations")).forEach((item, i) => {
    const at = child(child(path, "animations"), i);
    const animation = parseAnimation(item, at, urls, sheetFiles);
    if (animation.name in animations) throw new SpriteBundleError(at, `animation ${animation.name} is listed twice`);
    animations[animation.name] = animation;
  });
  return {
    id: string(o.id, child(path, "id"), NAME),
    footAnchor: geometry.footAnchor,
    frameSize: geometry.frameSize,
    animations,
    missing: strings(o.missing, child(path, "missing")),
    sheetFiles: [...sheetFiles].sort(),
  };
}

/** Props belong to the floor milestone: checked for structure here, not exposed. */
function checkProp(value: unknown, path: string, urls: Record<string, string>): void {
  const o = object(value, path, "BundleProp");
  string(o.id, child(path, "id"), NAME);
  string(o.licence, child(path, "licence"));
  string(o.source, child(path, "source"));
  parseSize(o.frame_size, child(path, "frame_size"));
  parsePoint(o.foot_anchor, child(path, "foot_anchor"));
  array(o.states, child(path, "states")).forEach((item, i) => {
    const at = child(child(path, "states"), i);
    const state = object(item, at, "BundlePropState");
    string(state.name, child(at, "name"), NAME);
    boolean(state.loop, child(at, "loop"));
    fileUrl(state.file, child(at, "file"), urls);
    parseFrames(state.frames, child(at, "frames"));
  });
}

function parseFileBytes(value: unknown, path: string): Record<string, number> {
  const bytes: Record<string, number> = {};
  array(value, path).forEach((item, i) => {
    const at = child(path, i);
    const o = object(item, at, "BundleFileEntry");
    string(o.version, child(at, "version"), VERSION);
    string(o.sha256, child(at, "sha256"), SHA256);
    bytes[string(o.path, child(at, "path"), FILE)] = integer(o.bytes, child(at, "bytes"), 0);
  });
  return bytes;
}

/** Null when the bundle leaves either null, which is allowed only with no characters. */
function parseGeometry(root: JsonObject): CharacterGeometry | null {
  if (root.frame_size === null || root.foot_anchor === null) return null;
  return { frameSize: parseSize(root.frame_size, "frame_size"), footAnchor: parsePoint(root.foot_anchor, "foot_anchor") };
}

/**
 * The one typed reading of a sprite bundle manifest. Integrity (hashes, file set,
 * bundle_version) is the importer's; this checks structure against the vendored v1 schema
 * and resolves every `mirror_of` direction to its source's sheet and frames.
 */
export function parseSpriteBundle(json: unknown, urls: Record<string, string>): SpriteBundle {
  const root = object(json, "", null);
  integer(root.schema_version, "schema_version", 1, 1);
  const directions = strings(root.directions, "directions");
  directions.forEach((name, i) => direction(name, child("directions", i)));
  const style = object(root.style, "style", "BundleStyleRef");
  string(style.id, "style.id", VERSION);
  string(style.sha256, "style.sha256", SHA256);
  const geometry = parseGeometry(root);
  const characters: Record<string, BundleCharacterSprites> = {};
  array(root.characters, "characters").forEach((item, i) => {
    if (!geometry) {
      const key = root.frame_size === null ? "frame_size" : "foot_anchor";
      throw new SpriteBundleError(key, "is null but the bundle has characters");
    }
    const character = parseCharacter(item, child("characters", i), geometry, urls);
    if (character.id in characters) throw new SpriteBundleError(child("characters", i), `character ${character.id} is listed twice`);
    characters[character.id] = character;
  });
  array(root.props, "props").forEach((item, i) => checkProp(item, child("props", i), urls));
  return {
    bundleVersion: string(root.bundle_version, "bundle_version", SHA256),
    characters,
    requiredAnimations: strings(root.required_animations, "required_animations"),
    fileBytes: parseFileBytes(root.files, "files"),
  };
}
