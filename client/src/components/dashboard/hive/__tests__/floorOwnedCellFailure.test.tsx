/**
 * An OWNED (animated) bundle cell whose sheet probe fails (criterion 10, spec R11).
 *
 * The seam this ticket built has two owners of one cell, and `cellRef` says which
 * (HiveSprite.tsx:38). The static owner has a failure path — probe fails, element
 * unmounts, legacy PNG in production and the magenta marker in dev. The ANIMATED
 * owner has none: `HiveSprite.tsx:63`'s `if (owned) return undefined;` means an owned
 * cell never probes and so never calls `onError`, and `useFloorMotion.ts:330-334`
 * REPORTS its probe's failure and then drops it. The body keeps a correctly-shaped,
 * permanently empty aspect-ratio box, and the toast says a standing pose is drawn
 * where nothing is.
 *
 * These tests pin the rendered RESULT, not the mechanism: R11 fixes that the handover
 * is per body id and leaves its shape to the implementer. The one structural thing
 * asserted is that the floor's cell is GONE — "the cell is gone" is the half that
 * stops a fix which merely paints a marker inside a cell the floor still owns.
 *
 * Every live body takes the static branch at this commit (`HIVE_SPRITE_BUNDLE_SOURCE
 * = null` AND `character: null`), so these inject the contract example and give the
 * bodies a character id, as every animation suite here does (spec R9, R10).
 *
 * Written before the handover exists: red at HEAD on the fallback's absence.
 */

import { act, render, waitFor } from "@testing-library/react";

import type { HiveCharacterId } from "../../../../lib/hive/cast";
import type { HiveRunStatus } from "../../../../lib/hive/runBodies";
import type { SpriteBundle } from "../../../../lib/hive/spriteBundle/types";
import { buildHiveWorld, type HiveWorldModel } from "../../../../lib/hive/worldModel";
import {
  __resetSpriteLoadFailuresForTest,
  getSpriteLoadFailures,
} from "../../../../lib/hive/spriteLoadFailures";
import { useToastStore } from "../../../../state/toastStore";
import { runBody } from "../../../../test/hiveRunBodies";
import {
  EXAMPLE_SHEET_PIXELS,
  captureFrames,
  exampleBundle,
  mockReducedMotion,
} from "../../../../test/hiveBundleFixture";
import { HiveClockProvider } from "../HiveClock";
import { HiveCssFloor } from "../HiveCssFloor";

/** The sheet probe answers on a microtask; a longer wait only slows a red run. */
const PROBE_WAIT = { timeout: 1_000 };

const GOOD_SHEET = "/assets/hero/canonical.png";
const BROKEN_SHEET = "/assets/hero/broken.png";

const realMatchMedia = window.matchMedia;
let restoreProbe: () => void = () => {};

beforeEach(() => {
  __resetSpriteLoadFailuresForTest();
  useToastStore.getState().clear();
  mockReducedMotion(true);
});

afterEach(() => {
  restoreProbe();
  window.matchMedia = realMatchMedia;
  jest.clearAllMocks();
});

interface SelectiveProbe {
  restore: () => void;
  /** Every url probed, in order, including re-probes. */
  probed: string[];
}

/**
 * A probe that fails only the urls named, and counts every attempt.
 *
 * Reduced motion is on in this suite deliberately: it removes the rAF loop from the
 * picture entirely, so a body that recovers did so through the handover rather than
 * because some later frame happened to repaint it.
 */
function selectiveProbe(failUrls: readonly string[]): SelectiveProbe {
  const real = window.Image;
  const probed: string[] = [];
  class ProbeImage {
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    naturalWidth = EXAMPLE_SHEET_PIXELS.w;
    naturalHeight = EXAMPLE_SHEET_PIXELS.h;
    set src(url: string) {
      probed.push(url);
      queueMicrotask(() => (failUrls.includes(url) ? this.onerror?.() : this.onload?.()));
    }
  }
  window.Image = ProbeImage as unknown as typeof Image;
  return {
    probed,
    restore: () => {
      window.Image = real;
    },
  };
}

/**
 * The example bundle with a SECOND character whose every sheet is `BROKEN_SHEET`.
 *
 * Per body, not per sheet (R11): two bodies may draw from different sheets, and one
 * failing sheet must not drop a body whose own sheet loaded. Two characters is the
 * only way to put two live bodies on two different sheets, because a sheet is a
 * property of the character's animation, not of the body.
 */
function bundleWithABrokenCharacter(): SpriteBundle {
  const bundle = exampleBundle("pam");
  const pam = bundle.characters.pam!;
  const broken = JSON.parse(JSON.stringify(pam)) as typeof pam;
  broken.id = "jim";
  for (const animation of Object.values(broken.animations)) {
    for (const resolved of Object.values(animation.directions)) resolved.sheetUrl = BROKEN_SHEET;
  }
  bundle.characters.jim = broken;
  return bundle;
}

/** One body per entry of `characters`, each with the character id given. */
function world(
  characters: readonly HiveCharacterId[],
  status: HiveRunStatus = "running",
): HiveWorldModel {
  const base = buildHiveWorld(
    characters.map((_, n) => runBody({ id: `run-${n}`, ticketId: `ticket-${n}`, status })),
    { skin: "officeplace" },
  );
  return {
    ...base,
    agents: base.agents.map((agent, n) => ({ ...agent, character: characters[n]! })),
  };
}

function renderFloor(model: HiveWorldModel, bundle: SpriteBundle) {
  return render(
    <HiveClockProvider speedMultiplier={1} timelineKey="owned-cell-failure">
      <HiveCssFloor model={model} bundle={bundle} />
    </HiveClockProvider>,
  );
}

function body(container: HTMLElement, n: number): HTMLElement {
  const el = container.querySelector<HTMLElement>(`[data-run-id="run-${n}"]`);
  if (!el) throw new Error(`run-${n} is not on the floor`);
  return el;
}

/** The floor-owned cell, if the floor still owns one for this body. */
function ownedCell(container: HTMLElement, n: number): HTMLElement | null {
  return body(container, n).querySelector<HTMLElement>(".hive-sprite__cell");
}

describe("an owned cell whose sheet probe fails (criterion 10, R11)", () => {
  it("draws the static fallback and leaves no floor-owned cell behind", async () => {
    // The whole criterion in one case. Red at HEAD on the first assertion: the
    // fallback never appears, because an owned cell's failure is reported and
    // dropped and HiveSprite is never told.
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    const { container } = renderFloor(world(["jim"]), bundleWithABrokenCharacter());

    const fallback = await waitFor(() => {
      const img = body(container, 0).querySelector<HTMLImageElement>("img");
      if (!img) throw new Error("the body drew no static fallback after its sheet failed");
      return img;
    }, PROBE_WAIT);

    // IS_DEV is false under Jest (src/test/viteEnvMock.ts), so this is production's
    // step-down: the legacy PNG, which `withGenericFallback` guarantees is non-null
    // for a floor body (HiveCssFloor.tsx:370).
    expect(fallback.getAttribute("src")).toBeTruthy();
    expect(fallback.getAttribute("src")).not.toBe(BROKEN_SHEET);

    // The other half: a marker painted INSIDE a cell the floor still owns would pass
    // the assertion above and leave the loop writing crops onto a dead sheet.
    expect(ownedCell(container, 0)).toBeNull();
  });

  it("never leaves the body as an empty aspect-ratio box", async () => {
    // The defect's exact rendered signature, named so a regression is legible: a
    // correctly-shaped cell with no backgroundImage, for ever. An implementation
    // that only stopped setting `aspectRatio` would still draw nothing.
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    const { container } = renderFloor(world(["jim"]), bundleWithABrokenCharacter());

    await waitFor(() => {
      const cell = ownedCell(container, 0);
      if (cell && cell.style.backgroundImage === "") {
        throw new Error("still an empty aspect-ratio box");
      }
    }, PROBE_WAIT);
    expect(ownedCell(container, 0)).toBeNull();
  });

  it("reports the failed sheet to the Alt+G panel exactly once", async () => {
    // The handover must not cost the report. A fix that routed the failure to the
    // body and stopped calling `reportSpriteLoadFailure` would empty the panel that
    // holds the url, which is the only place a developer can read it.
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    const { container } = renderFloor(world(["jim"]), bundleWithABrokenCharacter());

    await waitFor(() => expect(getSpriteLoadFailures()).toHaveLength(1), PROBE_WAIT);
    expect(getSpriteLoadFailures()[0]!.url).toBe(BROKEN_SHEET);
    expect(ownedCell(container, 0)).toBeNull();
  });
});

describe("the toast the floor itself raises (criterion 11, R12 wiring)", () => {
  it("does not claim a standing pose for a body the floor was animating", async () => {
    // Mock honesty: `spriteLoadFailures.test.ts` proves the FUNCTION has an animated
    // branch, and would still pass if `useFloorMotion`'s call site never set the
    // flag — the real wiring defect. This asserts the sentence an operator actually
    // reads when a floor body's sheet 404s, through the real call site.
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    renderFloor(world(["jim"]), bundleWithABrokenCharacter());

    await waitFor(
      () => expect(useToastStore.getState().toasts).toHaveLength(1),
      PROBE_WAIT,
    );
    expect(useToastStore.getState().toasts[0]!.message).not.toMatch(/\bpose\b/i);
  });
});

describe("the handover is keyed per body, not per sheet (R11)", () => {
  it("drops only the body whose own sheet failed", async () => {
    // The mutation this kills is the cheapest fix available: one module-level
    // `failed` flag, or a handover keyed on the url, drops every animated body on
    // the floor the moment any one sheet 404s. Both bodies are animated, both are
    // under the same floor, and only one sheet is broken.
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    const { container } = renderFloor(world(["jim", "pam"]), bundleWithABrokenCharacter());

    await waitFor(() => expect(ownedCell(container, 0)).toBeNull(), PROBE_WAIT);

    const survivor = ownedCell(container, 1);
    expect(survivor).not.toBeNull();
    expect(survivor!.style.backgroundImage).toContain(GOOD_SHEET);
    // And the healthy body keeps drawing a real frame, rather than merely keeping an
    // element: a cell that survived but went blank is the same defect moved.
    expect(survivor!.getAttribute("data-sprite-frame")).toBe("0");
  });

  it("keeps every cell when every sheet loads", async () => {
    // The converse, and the guard against a fix that unmounts the cell on any probe
    // outcome at all. Without this, "no cell remains" is satisfied by never
    // handing a cell over.
    restoreProbe = selectiveProbe([]).restore;
    const { container } = renderFloor(world(["pam", "jim"]), bundleWithABrokenCharacter());

    await waitFor(() => {
      expect(ownedCell(container, 0)).not.toBeNull();
      expect(ownedCell(container, 1)).not.toBeNull();
    }, PROBE_WAIT);
    expect(getSpriteLoadFailures()).toHaveLength(0);
  });
});

describe("the handover does not cache the failure (R11, out of scope)", () => {
  it("re-probes a failed sheet for the next body that needs it", async () => {
    // `sheetSize.ts:48` keeps failures out of `sizes` on purpose so the dev page's
    // Retry really retries. A handover that added its own failure cache to make
    // itself work would disarm that — and this suite's own first case would still
    // pass. Two bodies on the same broken sheet is two probes, not one remembered
    // answer.
    const probe = selectiveProbe([BROKEN_SHEET]);
    restoreProbe = probe.restore;
    const { container } = renderFloor(world(["jim", "jim"]), bundleWithABrokenCharacter());

    await waitFor(() => {
      expect(ownedCell(container, 0)).toBeNull();
      expect(ownedCell(container, 1)).toBeNull();
    }, PROBE_WAIT);

    expect(probe.probed.filter((url) => url === BROKEN_SHEET).length).toBeGreaterThan(1);
    // One toast, though: `reportSpriteLoadFailure`'s own per-url guard, not a cache.
    expect(getSpriteLoadFailures()).toHaveLength(1);
    expect(useToastStore.getState().toasts).toHaveLength(1);
  });
});

describe("the loop parks once a stepping body has fallen back (R11 + D6)", () => {
  /**
   * `jim`'s every sheet is broken AND `typing` is supplied, so a working `jim`
   * resolves to a MULTI-FRAME animation on a sheet that 404s: `steps` is true and the
   * probe fails. This is the one shape where the handover and D6's loop guard meet.
   */
  function brokenSteppingBundle(): SpriteBundle {
    const bundle = bundleWithABrokenCharacter();
    const jim = bundle.characters.jim!;
    jim.animations.typing = { ...jim.animations.walk!, name: "typing" };
    return bundle;
  }

  it("stops requesting frames for a body whose cell it no longer owns", async () => {
    // `failedBodies` drops the body out of `drawnAnimations` so `HiveSprite` draws the
    // static fallback — but the body's `BodyDraw` stays in `draws.current` with
    // `steps: true`, and `anyStepping()` reads that map. So `selectFrameRate` keeps
    // answering 15 and the floor re-requests a frame for ever, for a body that now
    // draws a static PNG and whose cell the loop does not even hold. That is the
    // ambient loop D6 and `motion_v1.md` exist to forbid, on a surface an operator
    // keeps open all day.
    mockReducedMotion(false);
    const frames = captureFrames();
    restoreProbe = selectiveProbe([BROKEN_SHEET]).restore;
    const { container } = renderFloor(world(["jim"]), brokenSteppingBundle());

    // The handover has happened: the static fallback is drawn and no owned cell is left.
    await waitFor(() => {
      expect(body(container, 0).querySelector("img")).not.toBeNull();
      expect(ownedCell(container, 0)).toBeNull();
    }, PROBE_WAIT);

    frames.request.mockClear();
    act(() => frames.pump(16));
    act(() => frames.pump(32));
    act(() => frames.pump(48));

    // The same ceiling the D6 parking cases use: one wake to discover there is
    // nothing to do is allowed; re-requesting for ever is not.
    expect(frames.request.mock.calls.length).toBeLessThanOrEqual(1);
  });
});

describe("a probe that fails after the body moved on (R11)", () => {
  /**
   * `pam`, whose sheets are the example's real ones, with `typing` supplied from
   * `walk` and `walk`'s sheet broken. A WORKING body therefore asks for the broken
   * sheet; a WAITING one falls back to `idle` on the good sheet.
   */
  function oneBrokenSheetBundle(): SpriteBundle {
    const bundle = exampleBundle("pam");
    const pam = bundle.characters.pam!;
    pam.animations.typing = { ...pam.animations.walk!, name: "typing" };
    for (const resolved of Object.values(pam.animations.walk!.directions)) {
      resolved.sheetUrl = BROKEN_SHEET;
    }
    for (const resolved of Object.values(pam.animations.typing.directions)) {
      resolved.sheetUrl = BROKEN_SHEET;
    }
    return bundle;
  }

  /** A probe the test fires by hand, so a slow 404 can land after the draw changed. */
  function deferredProbe(failUrls: readonly string[]) {
    const real = window.Image;
    const deferred: { url: string; fire: () => void }[] = [];
    class ProbeImage {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      naturalWidth = EXAMPLE_SHEET_PIXELS.w;
      naturalHeight = EXAMPLE_SHEET_PIXELS.h;
      set src(url: string) {
        if (failUrls.includes(url)) {
          deferred.push({ url, fire: () => this.onerror?.() });
          return;
        }
        queueMicrotask(() => this.onload?.());
      }
    }
    window.Image = ProbeImage as unknown as typeof Image;
    return { deferred, restore: () => void (window.Image = real) };
  }

  it("does not drop a body whose current sheet loaded", async () => {
    // The stale-closure defect. `syncDraws`'s `measureSheet(...).then` captures the
    // body id and the url it probed, and has no guard that the body still draws that
    // sheet when the answer arrives. A walk sheet that 404s slowly, for a body that
    // has since turned to a pose on a sheet that LOADED, still adds the id to
    // `failedBodies` — so the body falls back to its static PNG, and a toast names a
    // sheet it no longer asks for. R11 keys the handover per body precisely so that
    // one failing sheet cannot drop a body whose own sheet loaded; here it does.
    const probe = deferredProbe([BROKEN_SHEET]);
    restoreProbe = probe.restore;
    const bundle = oneBrokenSheetBundle();
    const { container, rerender } = renderFloor(world(["pam"], "running"), bundle);

    // The working body asked for the broken sheet; the 404 has not come back yet.
    await waitFor(() => expect(probe.deferred).toHaveLength(1), PROBE_WAIT);

    // It stops working before the answer arrives, and its new pose is on the good sheet.
    rerender(
      <HiveClockProvider speedMultiplier={1} timelineKey="owned-cell-failure">
        <HiveCssFloor model={world(["pam"], "awaiting")} bundle={bundle} />
      </HiveClockProvider>,
    );
    await waitFor(() => {
      const cell = ownedCell(container, 0);
      expect(cell).not.toBeNull();
      expect(cell!.style.backgroundImage).toContain(GOOD_SHEET);
    }, PROBE_WAIT);

    // The slow 404 finally lands, about a sheet this body no longer draws.
    await act(async () => {
      probe.deferred[0]!.fire();
      await Promise.resolve();
    });

    // The body is still the floor's to animate: it draws a resolved animation from a
    // sheet that loaded, and nothing about it failed.
    expect(body(container, 0).getAttribute("data-drawn-animation")).not.toBeNull();
    expect(getSpriteLoadFailures()).toHaveLength(0);
  });
});
