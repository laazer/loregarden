/**
 * The sheet-size probe, hoisted out of component state (plan decision 5).
 *
 * `HiveSprite.tsx:57-74` probes per element inside a `useEffect` and holds the answer
 * in component state. The floor's loop cannot reach that state, and an animated body
 * may draw from several sheets at once — the contract example draws `idle` from
 * `hero/canonical.png` and `walk` from `hero/walk.png`. Without a shared cache the
 * loop writes a `backgroundSize` it cannot compute and the body renders empty, which
 * is exactly the hole `SheetSprite`'s own comment names.
 *
 * Written before `sheetSize.ts` exists.
 */

import {
  __resetSheetSizesForTest,
  measureSheet,
  sheetSize,
  subscribeSheetSize,
} from "../sheetSize";
import { stubSheetProbe, EXAMPLE_SHEET_PIXELS } from "../../../../test/hiveBundleFixture";

const URL_A = "/assets/hero/canonical.png";
const URL_B = "/assets/hero/walk.png";

describe("sheetSize: a url -> size cache the loop and the component share", () => {
  let restoreProbe: () => void;

  beforeEach(() => {
    restoreProbe = stubSheetProbe("load");
    __resetSheetSizesForTest();
  });

  afterEach(() => {
    restoreProbe();
  });

  it("is null before the probe answers, which is honest rather than a zero", () => {
    // A zero reaches percentOffset's guard and silently draws the wrong cell; null
    // is the loading state the crop function already refuses to place.
    expect(sheetSize(URL_A)).toBeNull();
  });

  it("reports the natural size once the probe answers", async () => {
    const size = await measureSheet(URL_A);
    expect(size).toEqual(EXAMPLE_SHEET_PIXELS);
    expect(sheetSize(URL_A)).toEqual(EXAMPLE_SHEET_PIXELS);
  });

  it("keeps each sheet apart: two urls are two answers", async () => {
    // An animated body draws idle from one sheet and walk from another. A cache
    // keyed on anything but the url collapses them and crops walk against the
    // canonical sheet's geometry.
    await measureSheet(URL_A);
    expect(sheetSize(URL_A)).toEqual(EXAMPLE_SHEET_PIXELS);
    expect(sheetSize(URL_B)).toBeNull();
  });

  it("probes a url once however many bodies ask for it", async () => {
    // Fifteen bodies on the dev page's volume case draw from the same sheet. One
    // Image per body is fifteen decodes of the same PNG.
    const probes: string[] = [];
    const real = window.Image;
    class CountingProbe {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      naturalWidth = EXAMPLE_SHEET_PIXELS.w;
      naturalHeight = EXAMPLE_SHEET_PIXELS.h;
      set src(url: string) {
        probes.push(url);
        queueMicrotask(() => this.onload?.());
      }
    }
    window.Image = CountingProbe as unknown as typeof Image;
    try {
      await Promise.all([measureSheet(URL_A), measureSheet(URL_A), measureSheet(URL_A)]);
      await measureSheet(URL_A);
      expect(probes).toEqual([URL_A]);
    } finally {
      window.Image = real;
    }
  });

  it("notifies a subscriber when the size arrives, and stops after unsubscribe", async () => {
    const seen: (typeof EXAMPLE_SHEET_PIXELS | null)[] = [];
    const unsubscribe = subscribeSheetSize(URL_A, (size) => seen.push(size));
    await measureSheet(URL_A);
    expect(seen).toEqual([EXAMPLE_SHEET_PIXELS]);

    unsubscribe();
    __resetSheetSizesForTest();
    await measureSheet(URL_A);
    // Mutation guard: an unsubscribe that drops the wrong entry, or none, leaks a
    // callback into every later render of a long-lived floor.
    expect(seen).toEqual([EXAMPLE_SHEET_PIXELS]);
  });

  it("reports a failed probe rather than caching a size nobody measured", async () => {
    // The per-cell error state. Resolving to a made-up size here would draw a
    // garbled crop and report nothing, which `ts_no_silent_failures_check` refuses.
    restoreProbe();
    restoreProbe = stubSheetProbe("error");
    __resetSheetSizesForTest();
    await expect(measureSheet(URL_A)).resolves.toBeNull();
    expect(sheetSize(URL_A)).toBeNull();
  });

  it("re-probes a url whose earlier probe failed", async () => {
    // The Retry control. A cache that remembered the failure as a permanent null
    // would leave Retry doing nothing at all.
    restoreProbe();
    restoreProbe = stubSheetProbe("error");
    __resetSheetSizesForTest();
    expect(await measureSheet(URL_A)).toBeNull();

    restoreProbe();
    restoreProbe = stubSheetProbe("load");
    expect(await measureSheet(URL_A)).toEqual(EXAMPLE_SHEET_PIXELS);
  });
});
