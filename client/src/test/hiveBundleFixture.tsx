/**
 * The contract example bundle, and the three harnesses every animation test needs.
 *
 * `lg-hive-office-2783`. Nothing on the live floor can draw a bundle sprite at this
 * commit — `bundleData.ts` exports `HIVE_SPRITE_BUNDLE_SOURCE = null` and
 * `worldModel.ts` sets `character: null` on every body — so every test that observes
 * an animation injects the vendored example instead (spec R9, R10). The floor takes
 * its bundle as a prop for exactly this reason, so none of these tests needs a
 * `jest.mock` of the bundle module: the real parse, the real fallback table and the
 * real crop all run.
 */

import fs from "node:fs";
import path from "node:path";

import { parseSpriteBundle } from "../lib/hive/spriteBundle/parse";
import type { SpriteBundle } from "../lib/hive/spriteBundle/types";

const EXAMPLE_DIR = path.resolve(__dirname, "../lib/hive/spriteBundle/contract/example");

/** The urls `import_sprite_bundle.py` would mint for the example's three files. */
export const EXAMPLE_SHEET_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

/** The example's one sheet geometry, as the probe reports it: 2 columns x 3 rows of 120x168. */
export const EXAMPLE_SHEET_PIXELS = { w: 240, h: 504 };

/**
 * The vendored example, parsed, with its one character renamed to `characterId` so a
 * floor body can resolve it. Read once per suite: the manifest is on disk and a test
 * that re-reads it per case pays the read every time.
 */
let cached: Record<string, unknown> | null = null;
export function exampleBundle(characterId = "pam"): SpriteBundle {
  cached ??= JSON.parse(fs.readFileSync(path.join(EXAMPLE_DIR, "manifest.json"), "utf-8"));
  const raw = JSON.parse(JSON.stringify(cached)) as { characters: { id: string }[] };
  raw.characters[0]!.id = characterId;
  return parseSpriteBundle(raw, EXAMPLE_SHEET_URLS);
}

const REDUCE = "(prefers-reduced-motion: reduce)";

/** A `matchMedia` whose reduced-motion answer the test sets. */
export function mockReducedMotion(reduced: boolean): void {
  window.matchMedia = jest.fn((query: string) => ({
    matches: query === REDUCE && reduced,
    media: query,
    onchange: null,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    addListener: jest.fn(),
    removeListener: jest.fn(),
    dispatchEvent: jest.fn(),
  })) as unknown as typeof window.matchMedia;
}

export interface FrameCapture {
  /** The rAF spy itself: criterion 6 asserts its CALL COUNT is zero, not that none is pending. */
  request: jest.Mock;
  cancel: jest.Mock;
  /** Run every frame scheduled so far, once, at wall-clock `at`. */
  pump(at?: number): void;
  pending(): number;
}

/** rAF under the test's control: nothing runs unless the test pumps it. */
export function captureFrames(): FrameCapture {
  const callbacks: FrameRequestCallback[] = [];
  const request = jest.fn((cb: FrameRequestCallback) => {
    callbacks.push(cb);
    return callbacks.length;
  });
  const cancel = jest.fn();
  window.requestAnimationFrame = request as unknown as typeof window.requestAnimationFrame;
  window.cancelAnimationFrame = cancel as unknown as typeof window.cancelAnimationFrame;
  return {
    request,
    cancel,
    pump(at = 16) {
      const pending = callbacks.splice(0, callbacks.length);
      for (const cb of pending) cb(at);
    },
    pending: () => callbacks.length,
  };
}

/**
 * The sheet probe, answered synchronously on the microtask queue. `naturalWidth` is the
 * example's real sheet size, so a crop computed from it is the crop the browser would draw.
 */
export function stubSheetProbe(outcome: "load" | "error" = "load"): () => void {
  const real = window.Image;
  class ProbeImage {
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    naturalWidth = EXAMPLE_SHEET_PIXELS.w;
    naturalHeight = EXAMPLE_SHEET_PIXELS.h;
    set src(_url: string) {
      queueMicrotask(() => (outcome === "error" ? this.onerror?.() : this.onload?.()));
    }
  }
  window.Image = ProbeImage as unknown as typeof Image;
  return () => {
    window.Image = real;
  };
}
