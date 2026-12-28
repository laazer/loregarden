import { useSyncExternalStore } from "react";

import { IS_DEV } from "../../api/viteEnv";
import { pushToast } from "../../state/toastStore";

export interface SpriteLoadFailure {
  key: string;
  url: string;
}

export interface ReportSpriteLoadFailureOptions {
  isDev?: boolean;
  /**
   * The failed cell was an OWNED (animated) one, which the floor's tiered loop draws
   * rather than React (lg-hive-office-2783, spec R12). The non-dev sentence differs
   * because what is on screen differs: no pose is drawn at an animated cell, so the
   * message must name the static sprite criterion 10 steps down to instead.
   *
   * The caller always knows: `useFloorMotion`'s probe is by construction the animated
   * one and `HiveSprite`'s `fail()` the static one, so no call site has to guess.
   */
  animated?: boolean;
}

let failures: readonly SpriteLoadFailure[] = [];
let toasted = false;
const listeners = new Set<() => void>();

function toastMessage(key: string, isDev: boolean, animated: boolean): string {
  // Dev is one sentence for both branches: the magenta marker is what an owned cell
  // and a static one alike step down to, so the wording is already true (R12).
  // Non-dev differs because what is on screen differs — an animated cell draws no
  // pose of its own, so it falls back to the character's static sprite (R11).
  let drawn: string;
  if (isDev) drawn = "is marked in magenta";
  else if (animated) drawn = "is not animated; its static sprite is drawn instead";
  else drawn = "is drawn as its standing pose instead";
  return `${key} ${drawn}. Press Alt+G for the sprite list.`;
}

/**
 * The one place a sprite that failed to load is reported, from the DOM floor and the Pixi
 * scene alike. Recorded once per URL for the Alt+G panel; only the first failure in a page
 * session is toasted, because up to 13 figures can fail together.
 */
export function reportSpriteLoadFailure(
  key: string,
  url: string,
  options: ReportSpriteLoadFailureOptions = {},
): void {
  if (failures.some((failure) => failure.url === url)) return;
  failures = [...failures, { key, url }];
  for (const listener of listeners) listener();
  if (toasted) return;
  toasted = true;
  pushToast({
    tone: "warning",
    title: "Hive sprite failed to load",
    message: toastMessage(key, options.isDev ?? IS_DEV, options.animated ?? false),
  });
}

export function getSpriteLoadFailures(): readonly SpriteLoadFailure[] {
  return failures;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useSpriteLoadFailures(): readonly SpriteLoadFailure[] {
  return useSyncExternalStore(subscribe, getSpriteLoadFailures);
}

export function __resetSpriteLoadFailuresForTest(): void {
  failures = [];
  toasted = false;
  for (const listener of listeners) listener();
}
