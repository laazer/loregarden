/**
 * Moving a queued entry between lanes from the keyboard (lg-carry-product-3300, R3).
 *
 * `ts_ux_states_check.cjs` rule 7 flagged the waiting-entry row because
 * `draggable` was the only way to move it. The answer is one move item per lane
 * in the row's existing `⋯` menu — pointer and keyboard reaching one action
 * through one vocabulary — plus a `ux-ok:` waiver naming those items, because
 * rule 7 accepts only a key attribute on the flagged element itself.
 *
 * Separate from `ParallelQueueVisualization.test.tsx` on purpose: that file's
 * `move('entry-1', 2, 1)` drop-path test must stay green *unchanged*, and a
 * change to it is the signal that the pointer path moved. Nothing here touches
 * the drag.
 */

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import fs from "fs";
import path from "path";

import { renderWithRouter as render } from "../../test/renderWithRouter";
import { ParallelQueueVisualization } from "../ParallelQueueVisualization";
import { api } from "../../api/client";
import { useQueueStatus, type QueueStatusValue } from "../../state/QueueStatusContext";
import { queueLanesApi } from "../../lib/queueLanesApi";

jest.mock("../../state/QueueStatusContext", () => ({ useQueueStatus: jest.fn() }));

jest.mock("../../lib/queueLanesApi", () => ({
  queueLanesApi: {
    add: jest.fn(),
    remove: jest.fn(),
    move: jest.fn(),
    dismiss: jest.fn(),
    dismissLane: jest.fn(),
  },
}));

jest.mock("../../api/client", () => ({ api: { tickets: jest.fn().mockResolvedValue([]) } }));
jest.mock("../../lib/useAppNavigation", () => ({ navigateToTicket: jest.fn() }));

jest.mock("../QueueSlotTicketPicker", () => ({
  QueueSlotTicketPicker: () => null,
}));
jest.mock("../QueueAddToLaneModal", () => ({ QueueAddToLaneModal: () => null }));

const mockTickets = api.tickets as jest.MockedFunction<typeof api.tickets>;
const mockUseQueueStatus = useQueueStatus as jest.MockedFunction<typeof useQueueStatus>;
const mockMove = queueLanesApi.move as jest.Mock;

type Entry = Record<string, unknown>;

/** A queued entry, as the lane socket sends one. */
const entry = (id: string, code: string, position: number): Entry => ({
  entry_id: id,
  ticket_id: `ticket-${id}`,
  ticket_title: `Work for ${code}`,
  ticket_code: code,
  workspace_id: "ws-1",
  workspace_name: "loregarden",
  position,
  auto_approve: false,
  stop_at_stage_key: "",
  queued_at: null,
});

/** A run holding a slot, so that lane's menu trigger names the ticket too. */
const running = (slot: number, code: string) => ({
  run_id: `run-${slot}`,
  ticket_id: `ticket-run-${slot}`,
  ticket_title: `Running in ${slot}`,
  ticket_code: code,
  workspace_name: "loregarden",
  agent_id: "backend_implementer",
  agent_name: "Backend Implementer",
  stage_key: "implement",
  slot_number: slot,
  elapsed_seconds: 10,
  estimated_duration_seconds: 100,
  status: "running",
});

/**
 * Three lanes, deliberately asymmetric so a position computed from the wrong
 * lane is visible: lane 1 holds the entry under test plus one behind it, lane 2
 * is empty, lane 3 already has two queued and is busy.
 */
const lanes = () => [
  { slot_number: 1, running: running(1, "LG-101"), waiting: [entry("entry-1", "LG-102", 1), entry("entry-1b", "LG-109", 2)] },
  { slot_number: 2, running: null, waiting: [] },
  { slot_number: 3, running: running(3, "LG-301"), waiting: [entry("entry-3a", "LG-302", 1), entry("entry-3b", "LG-303", 2)] },
];

const baseStatus = {
  activeRuns: [],
  queuedRuns: [],
  lanes: lanes(),
  stats: {
    max_concurrent: 3,
    active_count: 2,
    available_slots: 1,
    queued_count: 4,
    total_slots_occupied: 2,
    longest_wait_seconds: 0,
  },
  estimatedClearSeconds: 480,
  isWebSocket: true,
  loading: false,
  workspaces: [],
  workspacesLoading: false,
  onQueueEvent: jest.fn(() => () => {}),
} as unknown as QueueStatusValue;

const withStatus = (overrides: Record<string, unknown> = {}) =>
  mockUseQueueStatus.mockReturnValue({ ...baseStatus, ...overrides } as QueueStatusValue);

beforeEach(() => {
  jest.clearAllMocks();
  mockTickets.mockResolvedValue([] as Awaited<ReturnType<typeof api.tickets>>);
  withStatus();
});

/** Renders the board, settles the running-child lookup, opens one row's menu. */
async function openRowMenu(trigger = "LG-102 actions") {
  render(<ParallelQueueVisualization />);
  await act(async () => {});
  fireEvent.click(screen.getByRole("button", { name: trigger }));
}

const moveItems = () =>
  screen
    .getAllByRole("menuitem")
    .filter((item) => /^(Move to slot \d+|Send to back of this lane)$/.test(item.textContent ?? ""));

describe("the move items a queued row's ⋯ menu offers", () => {
  // AC3 / AC6: one item per lane, named by slot number, in the row's existing
  // menu — not a second `⋯` trigger beside it.
  it("offers one move item per lane and adds no second menu trigger", async () => {
    await openRowMenu();

    expect(moveItems().map((item) => item.textContent)).toEqual([
      "Send to back of this lane",
      "Move to slot 2",
      "Move to slot 3",
    ]);

    const row = screen.getByTestId("lane-entry-entry-1");
    expect(within(row).getAllByRole("button", { name: /actions$/ })).toHaveLength(1);
  });

  // AC6: the item performs exactly what the drop performs — the back of the
  // *target* lane's queue.
  it("moves to the back of an empty destination lane", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));

    await waitFor(() => expect(mockMove).toHaveBeenCalledWith("entry-1", 2, 1));
  });

  // Mutants killed: a hardcoded position 1 (which the empty-lane case above
  // cannot tell apart from the real formula), and a position computed from the
  // *source* lane's length (2 waiting → 3, coincidentally also wrong here).
  // Lane 3 holds two, so the only right answer is 3.
  it("computes the position from the destination lane, not the source lane", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 3" }));

    await waitFor(() => expect(mockMove).toHaveBeenCalledWith("entry-1", 3, 3));
  });

  // AC6: the entry's own lane is named differently, and takes the same call
  // with its own lane number.
  it("sends an entry to the back of its own lane", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Send to back of this lane" }));

    await waitFor(() => expect(mockMove).toHaveBeenCalledWith("entry-1", 1, 3));
  });

  // AC6: an entry already last in its lane has nowhere to go within it.
  it("disables the own-lane item for the entry already at the back", async () => {
    await openRowMenu("LG-109 actions");

    expect(screen.getByRole("menuitem", { name: "Send to back of this lane" })).toBeDisabled();
    // The other lanes are still reachable — only the no-op is closed off.
    expect(screen.getByRole("menuitem", { name: "Move to slot 2" })).toBeEnabled();
  });

  // AC6: a second Enter on a focused item must not fire the move twice. The
  // weakness this kills is a handler that only sets `busyEntryId` and never
  // reads it back on the items.
  it("disables every move item while that entry's move is in flight", async () => {
    mockMove.mockReturnValue(new Promise(() => {}));
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));
    await waitFor(() => expect(mockMove).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole("button", { name: "LG-102 actions" }));
    for (const item of moveItems()) expect(item).toBeDisabled();

    // And a neighbouring entry is untouched — busy is per entry, not per board.
    // Scoped to that row: `useDismissOnOutside` closes the first menu on
    // `mousedown`, which `fireEvent.click` does not dispatch, so in jsdom alone
    // both panels are open at once and a board-wide query finds two items.
    const other = screen.getByTestId("lane-entry-entry-1b");
    fireEvent.click(within(other).getByRole("button", { name: "LG-109 actions" }));
    expect(within(other).getByRole("menuitem", { name: "Move to slot 2" })).toBeEnabled();
  });

  // AC6: nothing optimistic. The socket re-render is the state change, so a
  // resolved call with no socket update leaves the row where it was.
  it("draws nothing optimistic — the row stays until the socket says otherwise", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));
    await waitFor(() => expect(mockMove).toHaveBeenCalled());

    expect(
      within(screen.getByTestId("slot-1-queue")).getByTestId("lane-entry-entry-1"),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("slot-2-queue")).not.toBeInTheDocument();
  });

  // AC6: a lane with nothing queued renders no `Next in this lane` block, so it
  // contributes no move items of its own.
  it("renders no move items for a lane with no queued entries", () => {
    render(<ParallelQueueVisualization />);

    expect(screen.queryByTestId("slot-2-queue")).not.toBeInTheDocument();
  });
});

describe("where the keyboard lands after a move", () => {
  // AC8. The row unmounts from the source lane under the socket re-render, and
  // `OverflowMenu`'s own focus return would then leave the operator on `<body>`
  // — this ticket's defect reproduced one layer in.
  it("moves focus to the destination lane's menu trigger", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Lane 2 actions" })).toHaveFocus(),
    );
  });

  // Mutant killed: looking the destination up by building the literal string
  // `Lane ${n} actions`. A lane holding a running ticket is labelled
  // `Lane {N} · {ticket} actions` (ParallelQueueVisualization.tsx:93), so that
  // lookup finds nothing and focus silently stays put — passing the test above,
  // which happens to use the only idle lane.
  it("finds the destination trigger even when that lane is running a ticket", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 3" }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Lane 3 · LG-301 actions" })).toHaveFocus(),
    );
  });

  // AC8: a move with no visible confirmation is a move a keyboard operator
  // cannot tell happened.
  it("announces the move in a status region", async () => {
    mockMove.mockResolvedValue({ status: "moved" });
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));

    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Moved LG-102 to slot 2.");
  });

  // AC8's "a sibling of queue-inline-error, never the same element". Mutant
  // killed: reusing the `queue-inline-error` node for both, which would make a
  // success wipe a live error (and announce it as an alert).
  it("keeps the status region a separate node from the error region", async () => {
    mockMove.mockRejectedValue(new Error("Entry already started"));
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Entry already started");
    expect(alert).not.toHaveAttribute("role", "status");
    // No move happened, so nothing claims one did.
    const status = screen.queryByRole("status");
    expect(status?.textContent ?? "").not.toContain("Moved");
  });
});

describe("a refused move", () => {
  // AC6 / AC8: the refusal is surfaced, the entry keeps the lane and position
  // it already held, and the same menu item IS the retry.
  it("surfaces the refusal, loses nothing, and leaves the item available", async () => {
    mockMove.mockRejectedValue(new Error("Entry already started"));
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));
    expect(await screen.findByText("Entry already started")).toBeInTheDocument();

    const row = within(screen.getByTestId("slot-1-queue")).getByTestId("lane-entry-entry-1");
    expect(row).toBeInTheDocument();
    expect(within(row).getByText("1")).toBeInTheDocument();

    mockMove.mockResolvedValue({ status: "moved" });
    fireEvent.click(screen.getByRole("button", { name: "LG-102 actions" }));
    const retry = screen.getByRole("menuitem", { name: "Move to slot 2" });
    expect(retry).toBeEnabled();
    fireEvent.click(retry);

    await waitFor(() => expect(mockMove).toHaveBeenCalledTimes(2));
  });

  // The existing `Dismiss error` button is the way out, unchanged.
  it("can be dismissed", async () => {
    mockMove.mockRejectedValue(new Error("Entry already started"));
    await openRowMenu();

    fireEvent.click(screen.getByRole("menuitem", { name: "Move to slot 2" }));
    expect(await screen.findByText("Entry already started")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Dismiss error"));

    expect(screen.queryByText("Entry already started")).not.toBeInTheDocument();
  });
});

/**
 * Rule 7's drag-source branch is satisfied by a key attribute *on the flagged
 * element* or by a waiver on its span, and by nothing else — a menu item
 * elsewhere in the file is invisible to it. AC3 requires both the items and the
 * waiver, and AC7 requires the row itself gain neither a key handler nor focus.
 *
 * jsdom cannot answer either question: React props that were never attached
 * leave no trace in the DOM, and the waiver is a comment the compiler strips.
 * The source is therefore the subject under test, the same way
 * `formControlBaseline.test.ts` tests index.css.
 */
describe("the flagged draggable row, as source text", () => {
  const SOURCE = path.resolve(__dirname, "../ParallelQueueVisualization.tsx");

  /** The flagged `JSXOpeningElement`: the `<div … draggable …>` of the row. */
  function flaggedTag(): { lines: string[]; start: number; end: number } {
    const lines = fs.readFileSync(SOURCE, "utf8").split("\n");
    const draggable = lines.findIndex((line) => /^\s*draggable\s*$/.test(line));
    expect(draggable).toBeGreaterThan(-1);
    let start = draggable;
    while (start > 0 && !/<div\b/.test(lines[start])) start -= 1;
    let end = draggable;
    while (end < lines.length - 1 && !/^\s*>\s*$/.test(lines[end])) end += 1;
    return { lines, start, end };
  }

  it("carries no key handler and is not made focusable", () => {
    const { lines, start, end } = flaggedTag();
    const tag = lines.slice(start, end + 1).join("\n");

    // AC7: `onKeyDown` on a non-focusable <div> is reachable by nothing, and a
    // focusable row would be a second keyboard vocabulary for one action.
    expect(tag).not.toMatch(/onKey(Down|Up|Press)/);
    expect(tag).not.toMatch(/tabIndex/);
    // The pointer path is explicitly NOT removed.
    expect(tag).toMatch(/\bdraggable\b/);
    expect(tag).toMatch(/onDragStart/);
  });

  it("is waived with a ux-ok: naming the move items and why the gate cannot see them", () => {
    const { lines, start } = flaggedTag();
    // gate_waivers.cjs reads the element's own span plus the comment block
    // directly above its first line.
    const window = lines.slice(Math.max(0, start - 15), start + 1).join("\n");

    expect(window).toMatch(/ux-ok:/);
    const waiver = window.slice(window.indexOf("ux-ok:"));
    // It must name the control that performs the same action…
    expect(waiver).toMatch(/Move to slot/);
    // …and say why rule 7 cannot see it: only a key attribute on this element.
    expect(waiver).toMatch(/onKeyDown/);
    // The gate requires a reason of real length, not the marker alone.
    expect(waiver.replace("ux-ok:", "").trim().length).toBeGreaterThanOrEqual(12);
  });
});
