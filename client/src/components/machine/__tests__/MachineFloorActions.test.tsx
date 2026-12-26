/**
 * Every character and every row is a link, and the two agree.
 *
 * `lg-hive-workplace-900`, requirements **R13**, **R14**, **R15**, **R16**.
 * Running, finished, pending, wont_do and unknown open the ticket; blocked and
 * awaiting open the approval inbox *scoped to that run*, because an unfiltered
 * drawer is not an action: measured 2026-11-27 it held 14 pending approvals, 9
 * of them over a week old, the oldest from 2026-10-03.
 *
 * Written before the view exists.
 */

import { act, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  activeRun,
  activeRuns,
  characterFor,
  characters,
  floor,
  queue,
  renderFloor,
  rowFor,
  rows,
} from "./floorHarness";
import { navigateToTicket } from "../../../lib/useAppNavigation";
import { pushToast } from "../../../state/toastStore";
import { useUiStore } from "../../../state/uiStore";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicket: jest.fn(),
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));

const mockNavigate = navigateToTicket as jest.MockedFunction<typeof navigateToTicket>;
const mockToast = pushToast as jest.MockedFunction<typeof pushToast>;

beforeEach(() => {
  jest.clearAllMocks();
  act(() => {
    useUiStore.setState({ inboxOpen: false, inboxCollapsed: [], inboxFocusRun: null });
  });
});

const OPENS_TICKET = ["running", "succeeded", "queued", "cancelled", "nonsense_status"];

describe("click-through to the ticket (R13)", () => {
  it.each(OPENS_TICKET)("a %s row opens its ticket once", async (status) => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42", status })] });
    const { container } = renderFloor();

    await userEvent.click(rowFor(container, "r"));

    expect(mockNavigate).toHaveBeenCalledTimes(1);
    expect(mockNavigate).toHaveBeenCalledWith("ticket-42");
  });

  it("the character for the same run opens the same ticket (R13-b)", async () => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-42" })] });
    const { container } = renderFloor();

    await userEvent.click(characterFor(container, "r"));

    expect(mockNavigate).toHaveBeenCalledTimes(1);
    expect(mockNavigate).toHaveBeenCalledWith("ticket-42");
  });

  it("does not open the inbox for a running run", () => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "t" })] });
    const { container } = renderFloor();

    fireEvent.click(rowFor(container, "r"));

    expect(useUiStore.getState().inboxOpen).toBe(false);
  });

  it("a row with no ticket id navigates nowhere and says nothing (R13-c)", async () => {
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "" })] });
    const { container } = renderFloor();

    await userEvent.click(rowFor(container, "r"));

    expect(mockNavigate).not.toHaveBeenCalled();
    expect(mockToast).not.toHaveBeenCalled();
    expect(useUiStore.getState().inboxOpen).toBe(false);
  });

  it("keeps that row focusable", () => {
    // A no-op row that drops out of the tab order is a hole in the list, and
    // the list is the keyboard path to the floor.
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "" })] });
    const { container } = renderFloor();

    const row = rowFor(container, "r");
    expect(row).not.toBeDisabled();
    expect(row.tabIndex).toBeGreaterThanOrEqual(0);
  });
});

describe("click-through to the approval inbox, scoped to the run (R14)", () => {
  const AWAITING = activeRun({
    run_id: "run-await",
    ticket_id: "ticket-await",
    status: "awaiting_permission",
    workspace_slug: "blobert",
    workspace_name: "blobert",
    agent_name: "spec",
    stage_key: "spec",
    ticket_title: "Something needs a decision",
  });

  it("an awaiting row opens the drawer and records the run, without navigating (R14-a)", async () => {
    queue({ activeRuns: [AWAITING] });
    const { container } = renderFloor();

    await userEvent.click(rowFor(container, "run-await"));

    const state = useUiStore.getState();
    expect(state.inboxOpen).toBe(true);
    expect(state.inboxFocusRun).toMatchObject({
      runId: "run-await",
      ticketId: "ticket-await",
      workspaceSlug: "blobert",
      agentId: "spec",
      stageKey: "spec",
      status: "awaiting",
    });
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("a blocked row behaves the same way (R14-d)", async () => {
    queue({
      activeRuns: [activeRun({ run_id: "run-blocked", ticket_id: "t-b", status: "blocked" })],
    });
    const { container } = renderFloor();

    await userEvent.click(rowFor(container, "run-blocked"));

    expect(useUiStore.getState().inboxOpen).toBe(true);
    expect(useUiStore.getState().inboxFocusRun?.runId).toBe("run-blocked");
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it("an awaiting character opens the drawer too", async () => {
    queue({ activeRuns: [AWAITING] });
    const { container } = renderFloor();

    await userEvent.click(characterFor(container, "run-await"));

    expect(useUiStore.getState().inboxOpen).toBe(true);
    expect(useUiStore.getState().inboxFocusRun?.runId).toBe("run-await");
  });

  it("never writes the scoping into the persisted folding (R14-e)", async () => {
    // `inboxCollapsed` IS persisted (uiStore.ts:560). Collapsing three
    // workspaces to scope one open would change the operator's saved drawer
    // for good; the scoping is derived from `inboxFocusRun` at render time.
    act(() => {
      useUiStore.setState({ inboxCollapsed: ["approvals/loremaker"] });
    });
    queue({ activeRuns: [AWAITING] });
    const { container } = renderFloor();

    await userEvent.click(rowFor(container, "run-await"));

    expect(useUiStore.getState().inboxCollapsed).toEqual(["approvals/loremaker"]);
  });

  it("clears the scoping when the drawer closes (R14-e)", async () => {
    queue({ activeRuns: [AWAITING] });
    const { container } = renderFloor();
    await userEvent.click(rowFor(container, "run-await"));

    act(() => {
      useUiStore.getState().setInboxOpen(false);
    });

    expect(useUiStore.getState().inboxFocusRun).toBeNull();
    expect(useUiStore.getState().inboxCollapsed).toEqual([]);
  });

  it("records the run's own status rather than a fixed one", () => {
    // Mutation guard: writing `status: "awaiting"` for both arms loses the
    // distinction the drawer's no-approval sentence reads back.
    queue({
      activeRuns: [activeRun({ run_id: "run-blocked", ticket_id: "t", status: "blocked" })],
    });
    const { container } = renderFloor();

    fireEvent.click(rowFor(container, "run-blocked"));

    expect(useUiStore.getState().inboxFocusRun?.status).toBe("blocked");
  });
});

describe("keyboard and focus (R16)", () => {
  it("makes the rows the tab stops and the characters not (R16-a, R16-b)", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const stops = [
      ...floor(container).querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ];

    expect(rows(container).every((row) => stops.includes(row))).toBe(true);
    expect(characters(container).every((character) => !stops.includes(character))).toBe(true);
    for (const character of characters(container)) {
      expect(character.tabIndex).toBe(-1);
    }
  });

  it("puts the rows in document order ahead of nothing it skips", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const ordered = [
      ...floor(container).querySelectorAll<HTMLElement>('[data-testid="floor-row"]'),
    ].map((row) => row.dataset.runId);

    expect(ordered).toEqual(activeRuns(12).map((run) => run.run_id));
  });

  it("gives a character the same accessible name as its row (R16-b)", () => {
    queue({ activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    for (const run of activeRuns(3)) {
      expect(characterFor(container, run.run_id).getAttribute("aria-label")).toBe(
        rowFor(container, run.run_id).getAttribute("aria-label"),
      );
    }
  });

  it("keeps the character in the accessibility tree", () => {
    // `tabIndex={-1}` removes the tab stop, not the node: an `aria-hidden`
    // character is a click target a screen-reader user cannot see at all.
    queue({ activeRuns: activeRuns(1) });
    const { container } = renderFloor();

    expect(characters(container)[0]!.getAttribute("aria-hidden")).not.toBe("true");
  });

  it("builds a row's aria-label from the template (R16-c)", () => {
    queue({
      activeRuns: [
        activeRun({
          run_id: "r",
          ticket_id: "t",
          agent_name: "backend_implementer",
          stage_key: "implement",
          ticket_title: "Hive: a workspace-level view",
          workspace_name: "loregarden",
          status: "running",
          elapsed_seconds: 252,
        }),
      ],
    });
    const { container } = renderFloor();

    expect(rowFor(container, "r").getAttribute("aria-label")).toBe(
      "backend_implementer on implement, Hive: a workspace-level view in loregarden, running, running 4m 12s",
    );
  });

  it("says unknown in the place of a field the feed has no value for", () => {
    queue({
      activeRuns: [
        activeRun({
          run_id: "r",
          ticket_id: "t",
          agent_name: "",
          agent_id: "",
          stage_key: "",
          ticket_title: "",
          workspace_name: "",
          last_seen_at: null,
        }),
      ],
    });
    const { container } = renderFloor();

    const label = rowFor(container, "r").getAttribute("aria-label") ?? "";
    expect(label).toContain("unknown");
    // Never a blank where a field should be, and never a zero.
    expect(label).not.toMatch(/\s,\s*,/);
  });

  it("fires the row's action once on Enter and once on Space (R16-d)", () => {
    // A `div` with `onClick` would pass a click-only test; `<button>` gives
    // both keys free, and this is the assertion that it is one.
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "ticket-9" })] });
    const { container } = renderFloor();
    const row = rowFor(container, "r");

    fireEvent.keyDown(row, { key: "Enter", code: "Enter" });
    expect(mockNavigate).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(row, { key: " ", code: "Space" });
    expect(mockNavigate).toHaveBeenCalledTimes(2);
    expect(mockNavigate).toHaveBeenNthCalledWith(2, "ticket-9");
  });

  it("does not fire twice for one Enter", () => {
    // Mutation guard: an `onKeyDown` handler added beside a `<button>`'s own
    // activation double-fires, which on a navigation is two history entries.
    queue({ activeRuns: [activeRun({ run_id: "r", ticket_id: "t" })] });
    const { container } = renderFloor();

    fireEvent.keyDown(rowFor(container, "r"), { key: "Enter", code: "Enter" });

    expect(mockNavigate).toHaveBeenCalledTimes(1);
  });

  it("exposes the drawer opener's state and disables it while open (R16-e)", async () => {
    queue({
      activeRuns: [activeRun({ run_id: "a", ticket_id: "t", status: "awaiting_permission" })],
    });
    const { container } = renderFloor();
    const row = rowFor(container, "a");

    expect(row.getAttribute("aria-expanded")).toBe("false");

    await userEvent.click(row);

    expect(rowFor(container, "a").getAttribute("aria-expanded")).toBe("true");
    expect(rowFor(container, "a")).toBeDisabled();
  });

  it("returns focus to the row that opened the drawer (R15-c)", async () => {
    queue({ activeRuns: [
      ...activeRuns(3),
      activeRun({ run_id: "a", ticket_id: "t", status: "awaiting_permission" }),
    ] });
    const { container } = renderFloor();
    const row = rowFor(container, "a");
    row.focus();

    await userEvent.click(row);
    act(() => {
      useUiStore.getState().setInboxOpen(false);
    });

    expect(document.activeElement).toBe(rowFor(container, "a"));
  });

  it("returns focus to the character that opened the drawer (R15-d)", async () => {
    queue({
      activeRuns: [activeRun({ run_id: "a", ticket_id: "t", status: "blocked" })],
    });
    const { container } = renderFloor();

    await userEvent.click(characterFor(container, "a"));
    act(() => {
      useUiStore.getState().setInboxOpen(false);
    });

    expect(document.activeElement).toBe(characterFor(container, "a"));
  });
});
