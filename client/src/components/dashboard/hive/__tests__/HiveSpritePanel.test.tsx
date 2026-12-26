import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen, within } from "@testing-library/react";

import { HiveSpritePanel, type HiveSpritePanelProps } from "../HiveSpritePanel";
import { parseSpriteBundle } from "../../../../lib/hive/spriteBundle/parse";
import type { SpriteBundle } from "../../../../lib/hive/spriteBundle/types";
import { HIVE_SPRITE_BUNDLE } from "../../../../lib/hive/spriteBundle";
import {
  __resetSpriteLoadFailuresForTest,
  reportSpriteLoadFailure,
} from "../../../../lib/hive/spriteLoadFailures";

const EXAMPLE_MANIFEST_PATH = path.resolve(
  __dirname,
  "../../../../lib/hive/spriteBundle/contract/example/manifest.json",
);
const EXAMPLE_URLS: Record<string, string> = {
  "hero/canonical.png": "/assets/hero/canonical.png",
  "hero/walk.png": "/assets/hero/walk.png",
  "folder/canonical.png": "/assets/folder/canonical.png",
};

/** Verbatim D6 copy for a skin with no named cast. Any paraphrase is a different answer. */
const NO_NAMED_CAST = "This skin has no named cast — every agent is drawn as its role portrait.";

/**
 * `drawsNamedCast` is the prop this ticket adds (D6): this floor DRAWS a named cast, which
 * is the manifest flag AND at least one character resolving. Built through a cast so this
 * file type-checks before the prop exists and after; the rendered copy is what is asserted.
 */
function panelProps(props: {
  bundle: SpriteBundle;
  legacyCount: number;
  drawsNamedCast: boolean;
}): HiveSpritePanelProps {
  return props as unknown as HiveSpritePanelProps;
}

describe("HiveSpritePanel (R8 D2/D3/D7/D8/D10)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  it("renders verbatim D8 empty-state copy with no warning/magenta styling when bundle is null", () => {
    const { container } = render(
      <HiveSpritePanel
        {...panelProps({ bundle: HIVE_SPRITE_BUNDLE, legacyCount: 13, drawsNamedCast: true })}
      />,
    );

    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).toBeInTheDocument();
    expect(section).toHaveTextContent(
      "No sprite bundle imported — every character uses its legacy sprite.",
    );
    expect(section).toHaveTextContent("No sprite failed to load.");
    expect(section).toHaveTextContent("No substitutions.");
    expect(section).toHaveTextContent("13 characters use their legacy sprite");
    expect(container.querySelector(".hive-sprite-missing")).toBeNull();
  });

  it("renders bundle summary, failures list, and collapsed per-character substitution tables (D3/D7)", () => {
    const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
    const bundle = parseSpriteBundle(raw, EXAMPLE_URLS);
    reportSpriteLoadFailure("pam", "/assets/pam.png", { isDev: false });

    render(<HiveSpritePanel {...panelProps({ bundle, legacyCount: 12, drawsNamedCast: true })} />);

    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).toHaveTextContent(
      `bundle ${bundle.bundleVersion.slice(0, 12)} · 1 characters`,
    );
    expect(section).toHaveTextContent("Failed to load (1)");
    expect(section).toHaveTextContent("pam — /assets/pam.png");
    expect(section).toHaveTextContent("12 characters use their legacy sprite");

    const summary = screen.getByText(/hero — 18 substitutions/);
    const details = summary.closest("details")!;
    expect(details.open).toBe(false);

    const table = within(details).getByRole("table", { hidden: true });
    const headers = within(table)
      .getAllByRole("columnheader", { hidden: true })
      .map((th) => th.textContent);
    expect(headers).toEqual(["Animation", "Direction", "Drawn as"]);
  });

  // The region's tab stops are its <summary>s, so it carries no tabIndex of its own: a
  // ring on a region whose subtree already holds a tab stop is a second, dead stop.
  // (user-event's Tab skips <summary>, which browsers do stop on, so focus is placed directly.)
  it("holds its tab stops in each <summary>, which toggles its table (D10)", () => {
    const raw = JSON.parse(fs.readFileSync(EXAMPLE_MANIFEST_PATH, "utf-8"));
    const bundle = parseSpriteBundle(raw, EXAMPLE_URLS);

    render(<HiveSpritePanel {...panelProps({ bundle, legacyCount: 12, drawsNamedCast: true })} />);

    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).not.toHaveAttribute("tabindex");

    const summary = screen.getByText(/hero — 18 substitutions/);
    expect(summary.tagName).toBe("SUMMARY");
    summary.focus();
    expect(document.activeElement).toBe(summary);
    expect(section.contains(document.activeElement)).toBe(true);
    fireEvent.click(summary);
    expect(summary.closest("details")?.open).toBe(true);
  });

  // The shipped bundle is the --empty null module, so no <details> is ever rendered and the
  // failures list is plain <li>: with the panel scrolling (measured live at 343px of content
  // in a 301px box, max-height 50% / overflow auto), nothing in it is keyboard reachable.
  // D10 asks the scroll region to be one Tab stop; the scrollRegionsBaseline waiver claims a
  // <summary> in the subtree that this configuration never renders.
  it("keeps the scroll region keyboard reachable with the shipped bundle (D10)", () => {
    for (const name of ["mark", "helly", "irving", "dylan", "cobel", "michael", "jim", "pam"]) {
      // Not a real asset path any more — the 13 cast PNGs are deleted. Any string does:
      // the panel lists what it is told failed, it does not resolve the URL.
      reportSpriteLoadFailure(name, `/assets/bundle/${name}.png`);
    }

    render(
      <HiveSpritePanel
        {...panelProps({ bundle: HIVE_SPRITE_BUNDLE, legacyCount: 13, drawsNamedCast: true })}
      />,
    );

    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).toHaveTextContent("Failed to load (8)");
    const focusable = section.querySelectorAll(
      'a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex="-1"])',
    );
    const selfIsTabStop = section.getAttribute("tabindex") === "0";
    expect(selfIsTabStop || focusable.length > 0).toBe(true);
  });
});

describe("HiveSpritePanel — the no-named-cast sentence (C10, D6)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  /**
   * THE TRAP D6 names. `legacyCount` is computed from `sprites.character`, which is empty
   * for officeplace after the 13 cast PNGs go — so the panel would read "0 characters use
   * their legacy sprite", which is true and indistinguishable from "the bundle covers every
   * character". The sentence must be gated on `drawsNamedCast`, not on `legacyCount === 0`.
   */
  it("says it verbatim for a skin with no named cast", () => {
    render(
      <HiveSpritePanel
        {...panelProps({ bundle: HIVE_SPRITE_BUNDLE, legacyCount: 0, drawsNamedCast: false })}
      />,
    );
    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).toHaveTextContent(NO_NAMED_CAST);
    expect(section).not.toHaveTextContent("0 characters use their legacy sprite");
  });

  it("keeps the legacy-sprite sentence for a skin that declares a cast but has 0 legacy", () => {
    // Same legacyCount, opposite flag: this is the case `legacyCount === 0` cannot tell
    // apart, so it is the one that kills the wrong gate.
    render(
      <HiveSpritePanel
        {...panelProps({ bundle: HIVE_SPRITE_BUNDLE, legacyCount: 0, drawsNamedCast: true })}
      />,
    );
    const section = screen.getByRole("region", { name: "Sprites" });
    expect(section).toHaveTextContent("0 characters use their legacy sprite");
    expect(section).not.toHaveTextContent(NO_NAMED_CAST);
  });

  it("does not print both sentences at once", () => {
    for (const drawsNamedCast of [true, false]) {
      const { unmount } = render(
        <HiveSpritePanel
          {...panelProps({ bundle: HIVE_SPRITE_BUNDLE, legacyCount: 3, drawsNamedCast })}
        />,
      );
      const section = screen.getByRole("region", { name: "Sprites" });
      const saysNoCast = section.textContent?.includes(NO_NAMED_CAST) ?? false;
      const saysLegacy = section.textContent?.includes("characters use their legacy sprite") ?? false;
      expect([saysNoCast, saysLegacy]).toEqual(drawsNamedCast ? [false, true] : [true, false]);
      unmount();
    }
  });
});
