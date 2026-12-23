// kept-for: lg-hive-office-2781 - test-design stub; implement stage writes the parser (spec 0c0bf5b2 R2)
import type { SpriteBundle } from "./types";

/** A structurally invalid manifest; the message names the offending JSON path. */
export class SpriteBundleError extends Error {
  readonly path: string;

  constructor(path: string, message: string) {
    super(`${path}: ${message}`);
    this.name = "SpriteBundleError";
    this.path = path;
  }
}

export function parseSpriteBundle(_json: unknown, _urls: Record<string, string>): SpriteBundle {
  throw new Error("parseSpriteBundle is not implemented");
}
