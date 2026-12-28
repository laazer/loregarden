import { fireEvent, render, screen } from "@testing-library/react";

import { HiveClockHarness } from "../../../../test/hiveClockHarness";
import { runBody } from "../../../../test/hiveRunBodies";
import { buildHiveWorld } from "../../../../lib/hive/worldModel";
import { HiveCssFloor } from "../HiveCssFloor";

/**
 * The floor renders one character per live run.
 *
 * `lg-hive-workplace-900` removed crew expansion (R4: one run is one agent and
 * one body) and with it the assertions that a single testing agent put four
 * colleagues on the floor and that the statics stepped aside for them. What
 * survives is what the renderer draws from the model it is handed.
 *
 * Every render goes through `HiveClockHarness`: the floor takes its clock as
 * input (`lg-hive-office-2869`), so without a provider `useHiveClock` throws.
 */

const officeplaceModel = () =>
  buildHiveWorld([runBody({ id: "run-impl", agentId: "backend_implementer" })], {
    skin: "officeplace",
  });

describe("HiveCssFloor — officeplace background", () => {
  it("renders the background image as the floor", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    const floor = container.querySelector(".hive-css");
    expect(floor?.className).toContain("hive-css--scenery");
  });

  it("suppresses the drawn floor plan when a background image is present", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    // The image IS the floor — no drawn rooms, desks, props or doors on top of it.
    expect(container.querySelectorAll(".hive-css__room")).toHaveLength(0);
    expect(container.querySelectorAll(".hive-css__prop")).toHaveLength(0);
    expect(container.querySelector('[data-testid^="hive-door"]')).toBeNull();
  });

  it("still renders the NPC data layer on top of the background", () => {
    const model = buildHiveWorld([runBody({ id: "run-res", agentId: "research_librarian" })], {
      skin: "officeplace",
    });
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    expect(container.querySelectorAll(".hive-css__agent").length).toBeGreaterThan(0);
    expect(container.querySelectorAll(".hive-css__station").length).toBeGreaterThan(0);
  });
});

describe("HiveCssFloor — one body per run", () => {
  it("draws one character per run, not one per crew member", () => {
    const model = buildHiveWorld(
      [
        runBody({ id: "run-a", agentId: "static_qa" }),
        runBody({ id: "run-b", agentId: "static_qa" }),
      ],
      { skin: "officeplace" },
    );
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });

    expect(container.querySelectorAll(".hive-css__agent")).toHaveLength(2);
  });

  it("gives every character a sprite", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    const srcs = [...container.querySelectorAll<HTMLImageElement>(".hive-css__agent-avatar")].map(
      (img) => img.getAttribute("src"),
    );

    expect(srcs.length).toBeGreaterThan(0);
    expect(srcs.every(Boolean)).toBe(true);
  });

  it("draws one status card per character", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    expect(container.querySelectorAll(".hive-css__agent-card")).toHaveLength(1);
  });
});

describe("HiveCssFloor — Alt+G Sprites panel (R8 D7/D10)", () => {
  // Focus restoration on close needs a tab stop inside the panel, which only a bundle
  // with substitutions has: HiveCssFloorBundle.test.tsx holds that half of D10.
  it("opens the Sprites panel as a sibling of aria-hidden .hive-debug, and Alt+G closes it", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, {
      wrapper: HiveClockHarness,
    });

    expect(screen.queryByRole("region", { name: "Sprites" })).toBeNull();

    // Alt+G toggles debug overlay + Sprites panel.
    fireEvent.keyDown(window, { key: "g", altKey: true });

    const panel = screen.getByRole("region", { name: "Sprites" });
    expect(panel).toBeInTheDocument();
    // Must NOT be inside the aria-hidden .hive-debug layer.
    const debugLayer = container.querySelector(".hive-debug");
    expect(debugLayer).not.toBeNull();
    expect(debugLayer?.contains(panel)).toBe(false);

    fireEvent.keyDown(window, { key: "g", altKey: true });
    expect(screen.queryByRole("region", { name: "Sprites" })).toBeNull();
  });
});
