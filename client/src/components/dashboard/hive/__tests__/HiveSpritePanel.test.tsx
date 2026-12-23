import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen, within } from "@testing-library/react";

import { HiveSpritePanel } from "../HiveSpritePanel";
import { parseSpriteBundle } from "../../../../lib/hive/spriteBundle/parse";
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

describe("HiveSpritePanel (R8 D2/D3/D7/D8/D10)", () => {
  beforeEach(() => {
    __resetSpriteLoadFailuresForTest();
  });

  it("renders verbatim D8 empty-state copy with no warning/magenta styling when bundle is null", () => {
    const { container } = render(
      <HiveSpritePanel bundle={HIVE_SPRITE_BUNDLE} legacyCount={13} />,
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

    render(<HiveSpritePanel bundle={bundle} legacyCount={12} />);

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

    render(<HiveSpritePanel bundle={bundle} legacyCount={12} />);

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
});
