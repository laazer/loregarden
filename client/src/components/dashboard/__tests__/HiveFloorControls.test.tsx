import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";

import type { TicketDetail, WorkflowStageView } from "../../../api/client";
import { HIVE_ENABLED_SKIN_IDS, HIVE_SKINS } from "../../../lib/hive/skins";
import { HIVE_SPEED_MULTIPLIERS, hiveSpeedLabel } from "../../../lib/hive/speed";
import { useUiStore } from "../../../state/uiStore";
import { HiveSimulationPanel } from "../HiveSimulationPanel";

jest.mock("../../../api/client");

/**
 * lg-hive-office-2786 C8 — the action the floor leads to.
 *
 * Every control the operator reaches for next must stay present and operable after the art
 * removal, and none of them may depend on a deleted asset: the view toggle, replay,
 * speed, the skin control, and Alt+G for the Sprites panel. They are header `<button>`s and
 * a `<select>`, drawn from panel state, so the removal cannot reach them — which is exactly
 * the claim a test has to hold, because nothing else in the suite renders the header at all.
 *
 * NAMING, against C8's words: the shipped controls are "Office"/"Map" (C8's "Floor/Runs
 * view toggle"), and "Replay"/"Stop" (C8's "Play/Pause"). There is no Play/Pause button and
 * never was; the replay button is the transport control C8 is describing.
 */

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

const TICKET = {
  id: "ticket-1",
  stages: [
    stage({ key: "impl", name: "Implementation", agent_id: "backend_implementer" }),
    stage({ key: "test", name: "Testing", agent_id: "static_qa", status: "pending" }),
  ],
} as unknown as TicketDetail;

function Harness({ children }: { children?: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function renderPanel() {
  return render(<HiveSimulationPanel ticket={TICKET} />, { wrapper: Harness });
}

describe("Hive floor controls stay reachable after the art removal (C8)", () => {
  beforeEach(() => {
    // The panel reads view/speed/skin from the persisted uiStore; a test that inherited
    // another's speed index would assert a label it did not set.
    useUiStore.setState({ hiveView: "office", hiveSkin: "officeplace", hiveSpeedIndex: 1 });
  });

  it("renders the Office/Map view toggle and switches views", () => {
    renderPanel();
    const toggle = screen.getByRole("group", { name: "Hive view" });
    const office = within(toggle).getByRole("button", { name: "Office" });
    const map = within(toggle).getByRole("button", { name: "Map" });

    expect(office).toHaveAttribute("aria-pressed", "true");
    expect(map).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(map);
    // Operable, not merely present: the toggle actually moves and the pane follows.
    expect(screen.getByRole("button", { name: "Map" })).toHaveAttribute("aria-pressed", "true");
    expect(useUiStore.getState().hiveView).toBe("map");
    expect(document.querySelector(".hive-css")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Office" }));
    expect(useUiStore.getState().hiveView).toBe("office");
    expect(document.querySelector(".hive-css")).not.toBeNull();
  });

  it("renders the replay transport and toggles it", () => {
    renderPanel();
    const replay = screen.getByRole("button", { name: "Replay" });
    // Weakness this kills: a control rendered but permanently disabled reads as present.
    expect(replay).toBeEnabled();
    expect(replay).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(replay);
    const stop = screen.getByRole("button", { name: "Stop" });
    expect(stop).toHaveAttribute("aria-pressed", "true");
    expect(stop).toBeEnabled();

    fireEvent.click(stop);
    expect(screen.getByRole("button", { name: "Replay" })).toHaveAttribute("aria-pressed", "false");
  });

  it("renders the speed controls and changes the speed", () => {
    renderPanel();
    const group = screen.getByRole("group", { name: "Simulation speed" });
    const slower = within(group).getByRole("button", { name: "Slow down simulation" });
    const faster = within(group).getByRole("button", { name: "Speed up simulation" });
    expect(group).toHaveTextContent(hiveSpeedLabel(HIVE_SPEED_MULTIPLIERS[1]));

    fireEvent.click(faster);
    expect(useUiStore.getState().hiveSpeedIndex).toBe(2);
    expect(screen.getByRole("group", { name: "Simulation speed" })).toHaveTextContent(
      hiveSpeedLabel(HIVE_SPEED_MULTIPLIERS[2]),
    );

    fireEvent.click(slower);
    expect(useUiStore.getState().hiveSpeedIndex).toBe(1);
    // The ends are disabled rather than silently no-op, so the operator can see the limit.
    act(() => useUiStore.setState({ hiveSpeedIndex: 0 }));
    expect(screen.getByRole("button", { name: "Slow down simulation" })).toBeDisabled();
    act(() => useUiStore.setState({ hiveSpeedIndex: HIVE_SPEED_MULTIPLIERS.length - 1 }));
    expect(screen.getByRole("button", { name: "Speed up simulation" })).toBeDisabled();
  });

  /**
   * CORRECTION to C8's "the skin select". `HIVE_ENABLED_SKIN_IDS` is `["officeplace"]`, so
   * the panel renders a labelled readout, not a `<select>` — the `<select>` branch only
   * exists for more than one enabled skin. Both branches are asserted here so the criterion
   * is met whichever way the list stands when this lands, rather than pinning a `<select>`
   * that the shipped configuration does not draw.
   */
  it("renders the skin control, labelled, with the officeplace label", () => {
    renderPanel();
    if (HIVE_ENABLED_SKIN_IDS.length > 1) {
      const select = screen.getByRole("combobox", { name: "Hive simulation skin" });
      expect(select).toBeEnabled();
      expect(select).toHaveValue("officeplace");
      for (const id of HIVE_ENABLED_SKIN_IDS) {
        expect(within(select).getByRole("option", { name: HIVE_SKINS[id].label })).toBeInTheDocument();
      }
    } else {
      expect(screen.queryByRole("combobox", { name: "Hive simulation skin" })).toBeNull();
      expect(screen.getByText("Skin")).toBeInTheDocument();
      expect(screen.getByText(HIVE_SKINS.officeplace.label)).toBeInTheDocument();
    }
  });

  it("opens the Sprites panel with Alt+G from the floor, and closes it again", () => {
    renderPanel();
    expect(screen.queryByRole("region", { name: "Sprites" })).toBeNull();

    fireEvent.keyDown(window, { key: "g", altKey: true });
    expect(screen.getByRole("region", { name: "Sprites" })).toBeInTheDocument();

    fireEvent.keyDown(window, { key: "g", altKey: true });
    expect(screen.queryByRole("region", { name: "Sprites" })).toBeNull();
  });

  it("keeps every control in tab order and operable by keyboard", () => {
    const { container } = renderPanel();
    const header = container.querySelector(".hive-panel__header")!;
    const focusable = [...header.querySelectorAll<HTMLElement>("button, select")];
    // Office, Map, slower, faster, Replay — plus the skin select where one is drawn.
    expect(focusable.length).toBeGreaterThanOrEqual(5);
    for (const el of focusable) {
      expect(el).not.toHaveAttribute("tabindex", "-1");
      el.focus();
      expect(document.activeElement).toBe(el);
    }
  });
});
