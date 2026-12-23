import { useSyncExternalStore } from "react";

import { IS_DEV } from "../../api/viteEnv";
import { pushToast } from "../../state/toastStore";

export interface SpriteLoadFailure {
  key: string;
  url: string;
}

export interface ReportSpriteLoadFailureOptions {
  isDev?: boolean;
}

let failures: readonly SpriteLoadFailure[] = [];
let toasted = false;
const listeners = new Set<() => void>();

function toastMessage(key: string, isDev: boolean): string {
  const drawn = isDev ? "is marked in magenta" : "is drawn as its standing pose instead";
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
    message: toastMessage(key, options.isDev ?? IS_DEV),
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
