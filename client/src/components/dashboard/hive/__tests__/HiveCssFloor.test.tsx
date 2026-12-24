import { fireEvent, render, screen } from "@testing-library/react";

import { buildHiveWorld } from "../../../../lib/hive/worldModel";
import type { WorkflowStageView } from "../../../../api/client";
import { HiveClockHarness } from "../../../../test/hiveClockHarness";
import { HiveCssFloor } from "../HiveCssFloor";

const stage = (
  overrides: Partial<WorkflowStageView> & Pick<WorkflowStageView, "key" | "name" | "agent_id">,
): WorkflowStageView => ({
  status: "running",
  skill_name: "apply_patch",
  optional: false,
  note: "",
  stage_type: "agent",
  agents: [],
  ...overrides,
});

const officeplaceModel = () =>
  buildHiveWorld([stage({ key: "impl", name: "Implementation", agent_id: "backend_implementer" })], {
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
    // A research agent keeps Pam (coding crew) off the floor, so the
    // receptionist static stays at her desk for this assertion.
    const model = buildHiveWorld(
      [stage({ key: "res", name: "Research", agent_id: "research_librarian" })],
      { skin: "officeplace" },
    );
    const { container, queryByTestId } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });
    // Agents, stations and the receptionist are the "thin data layer" over the image.
    expect(container.querySelectorAll(".hive-css__agent").length).toBeGreaterThan(0);
    expect(container.querySelectorAll(".hive-css__station").length).toBeGreaterThan(0);
    expect(queryByTestId("hive-receptionist")).not.toBeNull();
  });
});

describe("HiveCssFloor — crewed stations", () => {
  const mdrModel = () =>
    buildHiveWorld([stage({ key: "test", name: "Testing", agent_id: "static_qa" })], {
      skin: "officeplace",
    });

  it("puts the whole MDR crew on the floor for one testing agent", () => {
    const { container } = render(<HiveCssFloor model={mdrModel()} />, { wrapper: HiveClockHarness });
    expect(container.querySelectorAll(".hive-css__agent")).toHaveLength(4);
  });

  it("gives every crew member a sprite", () => {
    const { container } = render(<HiveCssFloor model={mdrModel()} />, { wrapper: HiveClockHarness });
    const srcs = [...container.querySelectorAll<HTMLImageElement>(".hive-css__agent-avatar")].map(
      (img) => img.getAttribute("src"),
    );
    // Distinctness is asserted against the manifest instead: jest maps every
    // .png to one fileMock, so all four srcs are the same string here.
    expect(srcs).toHaveLength(4);
    expect(srcs.every(Boolean)).toBe(true);
  });

  it("shows a single status card for the crew, not one per body", () => {
    const { container } = render(<HiveCssFloor model={mdrModel()} />, { wrapper: HiveClockHarness });
    // Four colleagues, one agent — so one card, or the floor reads as four agents.
    expect(container.querySelectorAll(".hive-css__agent-card")).toHaveLength(1);
  });
});

describe("HiveCssFloor — static residents", () => {
  it("seats the MDR four at their desks when no testing agent is staffed", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    expect(container.querySelectorAll('[data-testid^="hive-mdr-"]')).toHaveLength(4);
  });

  it("hides the static MDR four while the testing crew works the floor", () => {
    const model = buildHiveWorld(
      [stage({ key: "test", name: "Testing", agent_id: "static_qa" })],
      { skin: "officeplace" },
    );
    // The crew bodies ARE mark/helly/irving/dylan — statics step aside so the
    // same face never appears twice.
    const { container } = render(<HiveCssFloor model={model} />, { wrapper: HiveClockHarness });
    expect(container.querySelectorAll('[data-testid^="hive-mdr-"]')).toHaveLength(0);
  });

  it("hides the receptionist while Pam is out as a coding crew body", () => {
    // Pam doubles as coding crew, so a staffed coding agent pulls her off the desk.
    const { queryByTestId } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });
    expect(queryByTestId("hive-receptionist")).toBeNull();
  });
});

describe("HiveCssFloor — Alt+G Sprites panel (R8 D7/D10)", () => {
  // Focus restoration on close needs a tab stop inside the panel, which only a bundle
  // with substitutions has: HiveCssFloorBundle.test.tsx holds that half of D10.
  it("opens the Sprites panel as a sibling of aria-hidden .hive-debug, and Alt+G closes it", () => {
    const { container } = render(<HiveCssFloor model={officeplaceModel()} />, { wrapper: HiveClockHarness });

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
