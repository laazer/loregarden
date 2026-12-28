export type HiveDirection = "north" | "east" | "south" | "west";

export interface SpriteRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface SpritePoint {
  x: number;
  y: number;
}

export interface SpriteSize {
  w: number;
  h: number;
}

export interface SpriteFrame {
  rect: SpriteRect;
  durationMs: number;
}

/** A direction as drawn: a mirrored one carries its source's sheet and frames. */
export interface ResolvedDirection {
  direction: HiveDirection;
  sheetUrl: string;
  frames: SpriteFrame[];
  mirrored: boolean;
  source: HiveDirection;
}

export interface BundleAnimation {
  name: string;
  loop: boolean;
  directions: Partial<Record<HiveDirection, ResolvedDirection>>;
}

export interface BundleCharacterSprites {
  id: string;
  footAnchor: SpritePoint;
  frameSize: SpriteSize;
  animations: Record<string, BundleAnimation>;
  missing: string[];
  /** Bundle paths of the sheets this character draws from. */
  sheetFiles: string[];
}

export interface SpriteBundle {
  bundleVersion: string;
  characters: Record<string, BundleCharacterSprites>;
  requiredAnimations: string[];
  /** Size in bytes of every file the manifest lists, by bundle path. */
  fileBytes: Record<string, number>;
}

/** What `bundleData.ts` exports: the raw manifest and the URL of each file it lists. */
export interface SpriteBundleSource {
  manifest: unknown;
  urls: Record<string, string>;
}
