/**
 * The dev floor case page (criterion 8 via D13, criterion 5's measurement surface).
 *
 * Nothing on the live floor can draw a bundle sprite at this commit — `bundleData.ts`
 * exports `HIVE_SPRITE_BUNDLE_SOURCE = null` AND `worldModel.ts` sets `character: null`
 * on every body, two independent reasons (spec R10). This page is therefore the only
 * surface on which criteria 1, 2, 5, 6 and 7 are observable, and it is where the
 * frameP95 evidence for criterion 5 is recorded from.
 *
 * D13 puts it at `client/hive-floor-cases.html` + `client/src/dev/hiveFloorCases/`,
 * overruling plan step 10's edits to `HiveGallery.tsx` and `cases.ts` — which also
 * takes this ticket off lg-hive-office-2873's file.
 *
 * Written before the page exists.
 */

import fs from "node:fs";
import path from "node:path";

import { render, screen, within } from "@testing-library/react";

import { BODY_ANIMATION } from "../../../lib/hive/bodyAnimation";
import { DIRECTION_ORDER } from "../../../lib/hive/spriteBundle/fallback";
import type { HiveAgentMotion } from "../../../lib/hive/worldModel";
import { mockReducedMotion, stubSheetProbe } from "../../../test/hiveBundleFixture";
import { HiveFloorCases } from "../HiveFloorCases";

const CLIENT_ROOT = path.resolve(__dirname, "../../../..");

const EVERY_MOTION: HiveAgentMotion[] = [
  "idle",
  "walking",
  "working",
  "waiting",
  "success",
  "ghost",
];

const realMatchMedia = window.matchMedia;
let restoreProbe: () => void = () => {};

beforeEach(() => {
  restoreProbe = stubSheetProbe("load");
  mockReducedMotion(false);
});

afterEach(() => {
  restoreProbe();
  window.matchMedia = realMatchMedia;
});

describe("the page's entry, and that it never ships (D13, R9)", () => {
  it("is its own html entry on the hive-gallery precedent", () => {
    const html = fs.readFileSync(path.join(CLIENT_ROOT, "hive-floor-cases.html"), "utf8");
    expect(html).toContain("/src/dev/hiveFloorCases/main.tsx");
    expect(html).toContain('<div id="root">');
  });

  it("records in main.tsx that `vite build` builds index.html alone", () => {
    // The property being copied from hive-gallery/main.tsx, said out loud: the
    // page is excluded because the build has one entry, not because of a flag.
    const main = fs.readFileSync(
      path.join(CLIENT_ROOT, "src/dev/hiveFloorCases/main.tsx"),
      "utf8",
    );
    expect(main).toMatch(/used-by: client\/hive-floor-cases\.html/);
    expect(main).toMatch(/index\.html alone/);
  });

  it("leaves lg-hive-office-2873's gallery files untouched", () => {
    // D13 overrules plan step 10 precisely so the sibling overlap disappears
    // rather than being managed.
    const gallery = fs.readFileSync(
      path.join(CLIENT_ROOT, "src/dev/hiveGallery/HiveGallery.tsx"),
      "utf8",
    );
    expect(gallery).not.toMatch(/hiveFloorCases|floor-cases/);
  });
});

describe("the case table: one row per state, one column per direction (D13)", () => {
  it("is a real <table> with a column for each of the four directions", () => {
    // ux_surfaces_v1.md section 3: a comparison across two axes is a table, and a
    // table is a real <table>.
    render(<HiveFloorCases />);
    const table = screen.getByRole("table", { name: /state/i });
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent?.trim().toLowerCase());
    for (const direction of DIRECTION_ORDER) {
      expect(headers).toContain(direction);
    }
  });

  it("has a row for every mapped state, naming its animation", () => {
    render(<HiveFloorCases />);
    const table = screen.getByRole("table", { name: /state/i });
    for (const motion of EVERY_MOTION) {
      const row = within(table).getByRole("row", { name: new RegExp(motion, "i") });
      expect(within(row).getByText(new RegExp(BODY_ANIMATION[motion].animation))).toBeTruthy();
    }
  });

  it("draws one body per cell: six states times four directions", () => {
    // Scoped to the table: the 15-body volume case below carries the same attribute
    // (its own case asserts on `[data-case-cell="volume:15"]`), so a page-wide count
    // is 25 by construction and would be asserting the wrong thing about the matrix.
    render(<HiveFloorCases />);
    const table = screen.getByRole("table", { name: /state/i });
    expect(table.querySelectorAll("[data-case-cell]")).toHaveLength(
      EVERY_MOTION.length * DIRECTION_ORDER.length,
    );
  });

  it("reports the substitution the example bundle makes, rather than hiding it", () => {
    // `fallback.ts` has modelled `substituted: {animation?, direction?}` all along
    // and nothing in the UI has ever surfaced it. The accepted limit this makes
    // visible: the example authors `walk` in SOUTH and EAST only, so west is a
    // mirror of east and north borrows south's art.
    //
    // NORTH substitutes a DIRECTION, not an animation. ui-design trap 2 and spec R9
    // both say north "falls back through ANIMATION_FALLBACK to a single-frame idle";
    // read against `resolveAnimation`, that is wrong — `ANIMATION_FALLBACK` is
    // consulted only when the animation itself is undrawable, and `walk` IS drawable,
    // so `resolveDirection`'s own list (south first) returns walk's SOUTH frames.
    // The limit is milder than the artifacts predicted: the walk steps in all four
    // directions, with north showing the south-facing art.
    const { container } = render(<HiveFloorCases />);
    const north = container.querySelector<HTMLElement>('[data-case-cell="walking:north"]');
    expect(north).not.toBeNull();
    expect(north!.textContent).toMatch(/south/);
    const west = container.querySelector<HTMLElement>('[data-case-cell="walking:west"]');
    expect(west!.textContent).toMatch(/mirror of east/);
    // And the one the bundle authors directly reports no substitution at all.
    const south = container.querySelector<HTMLElement>('[data-case-cell="walking:south"]');
    expect(south!.textContent).not.toMatch(/mirror|idle/);
  });

  it("names the frame count and the cadence in each row's readout", () => {
    const { container } = render(<HiveFloorCases />);
    const readout = container.querySelector<HTMLElement>('[data-case-readout="walking"]');
    expect(readout).not.toBeNull();
    expect(readout!.tagName).toBe("DL");
    expect(readout!.textContent).toMatch(/frames/i);
    expect(readout!.textContent).toMatch(/ms/);
  });
});

describe("the five states carry the design artifact's copy verbatim (criterion 8)", () => {
  it("says what an unmeasured sheet is waiting for, with no spinner", () => {
    restoreProbe();
    // A probe that never answers: the loading state, held open.
    const real = window.Image;
    window.Image = class {
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_url: string) {}
    } as unknown as typeof Image;
    try {
      const { container } = render(<HiveFloorCases />);
      expect(container.textContent).toContain("Measuring sheet");
      expect(container.querySelector(".pane-skeleton")).toBeNull();
    } finally {
      window.Image = real;
      restoreProbe = stubSheetProbe("load");
    }
  });

  it("says what an empty bundle would mean, and names both tickets that fill it", () => {
    // The empty state must not look like the error state, and must say what would
    // be here and how to get one. Every live body is on this branch today.
    const { container } = render(<HiveFloorCases />);
    expect(container.textContent).toContain(
      "No bundle character for this body — drawing its static sprite.",
    );
    expect(container.textContent).toContain("blob-sprite-studio-227");
    expect(container.textContent).toContain("lg-hive-workplace-74");
  });

  it("fails one cell rather than the page, with a Retry and the manifest link", async () => {
    restoreProbe();
    restoreProbe = stubSheetProbe("error");
    render(<HiveFloorCases />);
    // Awaited, because the probe answers on a MICROTASK (this file's own stub says
    // so) and microtasks queued inside an effect do not run before the next
    // statement of a synchronous test. A failure the page has not heard about yet is
    // not a page that swallowed it.
    expect((await screen.findAllByRole("button", { name: /retry/i })).length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: /manifest/i })).toBeTruthy();
  });

  it("gives Play/Hold one control with aria-pressed, not two that both fire", () => {
    // The in-flight state: a second click must hold rather than re-fire the action.
    render(<HiveFloorCases />);
    const play = screen.getAllByRole("button", { name: /play|hold/i })[0]!;
    expect(play).toHaveAttribute("aria-pressed");
    expect(screen.getAllByRole("button", { name: /replay/i }).length).toBeGreaterThan(0);
  });

  it("is reachable by keyboard: a Cases index of anchors, every control a real button", () => {
    const { container } = render(<HiveFloorCases />);
    expect(screen.getByRole("navigation", { name: /cases/i })).toBeTruthy();
    for (const heading of container.querySelectorAll("[data-case-heading]")) {
      expect(heading.getAttribute("tabindex")).toBe("-1");
    }
    // Nothing here opens or dismisses, so nothing traps focus — said out loud
    // rather than left silent.
    expect(container.querySelector("[role='dialog']")).toBeNull();
  });
});

describe("the 15-body volume case (criterion 5, D4)", () => {
  it("renders fifteen bodies with the debug readings seam on", () => {
    // 15 is 2 above the measured all-time peak of 13, so it is a headroom ceiling
    // rather than the design centre. The number recorded in the evidence artifact
    // is read from THIS case, with the body count and the commit beside it.
    const { container } = render(<HiveFloorCases />);
    const volume = container.querySelector<HTMLElement>('[data-case-cell="volume:15"]');
    expect(volume).not.toBeNull();
    expect(volume!.querySelectorAll("[data-run-id]")).toHaveLength(15);
    expect(within(volume!).getByLabelText("Floor cost readings")).toBeTruthy();
  });

  it("exposes frameP95 by name, which is what '60 fps' means here", () => {
    // A frame BUDGET of frameP95 <= 16.7 ms — the rAF interval the floor already
    // samples at useFloorMotion.ts:245 — not the 60 fps interaction tier (spec R6).
    const { container } = render(<HiveFloorCases />);
    const volume = container.querySelector<HTMLElement>('[data-case-cell="volume:15"]')!;
    const p95 = volume.querySelector('[data-reading="frame-p95"]');
    expect(p95).not.toBeNull();
  });
});
