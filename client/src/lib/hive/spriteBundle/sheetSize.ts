/**
 * A url → natural-size cache for sprite sheets, shared by the React path and the
 * floor's imperative loop (plan decision 5).
 *
 * `HiveSprite` used to probe per element inside a `useEffect` and hold the answer in
 * component state. The loop cannot reach that state, and one animated body may draw
 * from several sheets at once — the contract example draws `idle` from
 * `hero/canonical.png` and `walk` from `hero/walk.png`. Without a shared cache the
 * loop writes a `backgroundSize` it cannot compute and the body renders empty, which
 * is exactly the hole `SheetSprite`'s own comment named.
 */

import type { SpriteSize } from "./types";

const sizes = new Map<string, SpriteSize>();
const inFlight = new Map<string, Promise<SpriteSize | null>>();
const subscribers = new Map<string, Set<(size: SpriteSize | null) => void>>();

/**
 * The measured size, or `null` while it is unknown. `null` rather than a zero: a
 * zero reaches `percentOffset`'s guard and silently draws the wrong cell, where
 * `null` is the loading state `cropStyle` already refuses to place.
 */
export function sheetSize(url: string): SpriteSize | null {
  return sizes.get(url) ?? null;
}

function announce(url: string, size: SpriteSize | null): void {
  for (const onSize of subscribers.get(url) ?? []) onSize(size);
}

/**
 * Probe `url` once however many bodies ask for it, and resolve to its natural size,
 * or to `null` when the probe fails. A failure is not cached as a permanent answer,
 * so a Retry control really does retry; the caller is the one that reports it
 * (`reportSpriteLoadFailure`), because only the caller knows which sprite asked.
 */
export function measureSheet(url: string): Promise<SpriteSize | null> {
  const known = sizes.get(url);
  if (known) return Promise.resolve(known);
  const pending = inFlight.get(url);
  if (pending) return pending;
  const probe = new Promise<SpriteSize | null>((resolve) => {
    const image = new Image();
    image.onload = () => {
      const size = { w: image.naturalWidth, h: image.naturalHeight };
      sizes.set(url, size);
      inFlight.delete(url);
      announce(url, size);
      resolve(size);
    };
    image.onerror = () => {
      // Not cached: remembering the failure as a permanent null leaves Retry doing
      // nothing at all. The null travels to every subscriber so each cell can show
      // its own error state rather than an empty box forever.
      inFlight.delete(url);
      announce(url, null);
      resolve(null);
    };
    image.src = url;
  });
  inFlight.set(url, probe);
  return probe;
}

/** Called when `url`'s size arrives. Returns the unsubscribe. */
export function subscribeSheetSize(
  url: string,
  onSize: (size: SpriteSize | null) => void,
): () => void {
  let forUrl = subscribers.get(url);
  if (!forUrl) {
    forUrl = new Set();
    subscribers.set(url, forUrl);
  }
  forUrl.add(onSize);
  return () => {
    const live = subscribers.get(url);
    if (!live) return;
    live.delete(onSize);
    if (live.size === 0) subscribers.delete(url);
  };
}

/** Drop every measurement and subscriber. Test-only. */
export function __resetSheetSizesForTest(): void {
  sizes.clear();
  inFlight.clear();
  subscribers.clear();
}
