/**
 * lg-work-model-2853 R5 (AC7, AC8, AC11) — the board's answer to "why won't
 * this piece start, and what clears that hold?"
 *
 * Two traps the plan found, both in this file:
 *
 *  - `InitiativeBoard.tsx:134` clears the selection in the start mutation's
 *    `onSuccess` UNCONDITIONALLY. AC11 forbids that on a partial refuse: the
 *    operator's next move is the clear action on the tiles that did not start,
 *    and a cleared selection takes them away.
 *  - `start_ready_work` used to answer `dict[str, str]`, so every refusal read
 *    "refused — see the autopilot log". The toast asserted here can only name a
 *    reason the structured outcome carries.
 *
 * AC7 keeps the hold as a tile HINT — no new column, no not-runnable filter —
 * so the board stays the surface it was at 215 open items under one initiative.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../../api/client";
import type { MilestoneSchedule, PlanNode, StartWorkOutcome } from "../../../../api/initiativeApi";
import type { StartHold, TicketState, TicketSummary } from "../../../../api/types";
import { useResolveConceptualStore } from "../../../../state/resolveConceptualStore";
import { useTicketPeekStore } from "../../../../state/ticketPeekStore";
import { useToastStore } from "../../../../state/toastStore";
import { InitiativeBoard } from "../InitiativeBoard";

jest.mock("../../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

const INITIATIVE = "init1";
const MILESTONE = "m-1";

const NO_CRITERIA: StartHold = {
  codes: ["no_criteria"],
  reasons: { no_criteria: "It has no success criteria, so nothing says when it is done." },
  clear_action: "add_criteria",
};

const CONCEPTUAL: StartHold = {
  codes: ["conceptual"],
  reasons: { conceptual: "It is still conceptual: the approach has not been tried." },
  clear_action: "resolve_conceptual",
};

function milestone(): MilestoneSchedule {
  return {
    id: MILESTONE,
    external_id: "lg-m-1",
    title: "Work model stage 1",
    state: "backlog",
    workspace_slug: "loregarden",
    work_item_type: "milestone",
    member: false,
    plan_order: 0,
    counts: {},
  } as unknown as MilestoneSchedule;
}

function ticket(
  id: string,
  title: string,
  startHold: StartHold | null = null,
  state: TicketState = "backlog",
): TicketSummary {
  return {
    id,
    external_id: `lg-board-${id}`,
    title,
    state,
    priority: 3,
    workspace_slug: "loregarden",
    work_item_type: "feature",
    parent_ticket_id: MILESTONE,
    blocked_on: null,
    waiting_on: [],
    stages: [],
    start_hold: startHold,
  } as unknown as TicketSummary;
}

function milestoneRow(): TicketSummary {
  return { ...ticket(MILESTONE, "the milestone"), work_item_type: "milestone" } as TicketSummary;
}

function node(id: string): PlanNode {
  return {
    id,
    external_id: `lg-board-${id}`,
    title: "node",
    workspace_slug: "loregarden",
    state: "backlog",
    status: "ready",
    lane: "lane-0",
    milestone_id: MILESTONE,
    deps: [],
    waiting_on: [],
    external: false,
  } as unknown as PlanNode;
}

const HELD = ticket("held", "Add the importer", NO_CRITERIA);
const CONCEPT = ticket("concept", "Shape the grammar", CONCEPTUAL);
const FINE = ticket("fine", "Wire the deck importer");
const BOARD = [milestoneRow(), HELD, CONCEPT, FINE];

function renderBoard(onStart = jest.fn().mockResolvedValue({})) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <InitiativeBoard
          initiativeId={INITIATIVE}
          milestones={[milestone()]}
          nodes={[HELD, CONCEPT, FINE].map((t) => node(t.id))}
          onNeedsPerson={jest.fn().mockResolvedValue(undefined)}
          onStart={onStart}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, onStart };
}

function outcome(over: Partial<StartWorkOutcome> = {}): StartWorkOutcome {
  return { status: "queued", detail: "queued", start_hold: null, ...over } as StartWorkOutcome;
}

/** The tile for a ticket: `KanbanColumns` renders one `<li>` per ticket. */
function tile(title: string): HTMLElement {
  const found = screen.getByText(title).closest("li");
  if (!found) throw new Error(`no tile around ${title}`);
  return found as HTMLElement;
}

async function selectTile(title: string) {
  await userEvent.click(screen.getByRole("checkbox", { name: `Select ${title}` }));
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.tickets = jest.fn().mockResolvedValue(BOARD);
  useToastStore.setState({ toasts: [] });
  useTicketPeekStore.getState().close();
  useResolveConceptualStore.getState().close();
});

function toasts() {
  return useToastStore.getState().toasts;
}

describe("the tile hint (AC7, AC8)", () => {
  it("names the hold and its reason on the held tile", async () => {
    renderBoard();

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    expect(tile("Add the importer")).toHaveTextContent(/no criteria/i);
    expect(tile("Add the importer")).toHaveTextContent(NO_CRITERIA.reasons.no_criteria!);
  });

  it("shows no hold hint on a runnable tile", async () => {
    // AC8 empty state: "start_hold null → no hold hint". The control for the
    // test above, and the one an always-render implementation fails.
    renderBoard();

    await waitFor(() => expect(screen.getByText("Wire the deck importer")).toBeInTheDocument());
    expect(tile("Wire the deck importer")).not.toHaveTextContent(/no criteria|conceptual/i);
  });

  it("gives the clear action an accessible name carrying the ticket title", async () => {
    // AC8 keyboard: "a focusable control with accessible name including ticket
    // title". The board shows up to 215 tiles, so "Add criteria" alone is 90
    // identically named buttons — unusable by a screen reader and ambiguous to
    // an agent driving the UI by role and name.
    renderBoard();

    const action = await screen.findByRole("button", { name: /add criteria.*Add the importer/i });
    expect(tile("Add the importer")).toContainElement(action);
  });

  it("opens the criteria editor for the tile's own ticket", async () => {
    renderBoard();

    const action = await screen.findByRole("button", { name: /add criteria.*Add the importer/i });
    await userEvent.click(action);

    expect(useTicketPeekStore.getState().peek?.ticketId).toBe("held");
  });

  it("opens Resolve conceptual for a conceptual tile", async () => {
    // Both clear actions appear on one board, so the control cannot be chosen
    // once for the whole surface.
    renderBoard();

    const action = await screen.findByRole("button", {
      name: /resolve conceptual.*Shape the grammar/i,
    });
    await userEvent.click(action);

    expect(useResolveConceptualStore.getState().ticketId).toBe("concept");
  });

  it("keeps Select and the tile's own link working beside the hint", async () => {
    // AC8: "Select + Open ticket unchanged". A hint appended inside the tile
    // foot can swallow the checkbox's label or its click target.
    renderBoard();

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    await selectTile("Add the importer");

    expect(screen.getByRole("checkbox", { name: "Select Add the importer" })).toBeChecked();
  });

  it("adds no hold column and no not-runnable filter", async () => {
    // AC7: "hold is a tile hint / attn-row, not a new column"; out_of_scope:
    // "A not-runnable board filter or a hold column". ui-design measured 90 of
    // 2,196 and deliberately kept the existing Show-all caps.
    renderBoard();

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    expect(screen.queryByRole("combobox", { name: /not.runnable|hold/i })).toBeNull();
    expect(screen.queryByText(/^on hold$/i)).toBeNull();
  });
});

describe("Start now (AC11)", () => {
  it("warns with the id, the reason and the clear action for a held refusal", async () => {
    // AC11: "the existing warning toast listing id + reason + clear_action".
    // Under the old `dict[str, str]` every refusal read "refused — see the
    // autopilot log", which is the string this assertion exists to outlaw.
    const onStart = jest.fn().mockResolvedValue({
      held: outcome({ status: "refused", detail: "held", start_hold: NO_CRITERIA }),
    });
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    await selectTile("Add the importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    await waitFor(() => expect(toasts()).toHaveLength(1));
    const [toast] = toasts();
    expect(toast.tone).toBe("warning");
    expect(`${toast.title} ${toast.message}`).toContain("lg-board-held");
    expect(toast.message).toContain(NO_CRITERIA.reasons.no_criteria!);
    expect(toast.message).toMatch(/add criteria/i);
  });

  it("keeps the selection when part of the batch refuses", async () => {
    // AC11: "clear selection only on full success so partial refuse can still
    // open the clear action". `:134`'s `onSuccess: () => setSelected(new Set())`
    // runs on a resolved mutation, and a batch where one ticket refused still
    // resolves.
    const onStart = jest.fn().mockResolvedValue({
      held: outcome({ status: "refused", detail: "held", start_hold: NO_CRITERIA }),
      fine: outcome(),
    });
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    await selectTile("Add the importer");
    await selectTile("Wire the deck importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    await waitFor(() => expect(toasts()).toHaveLength(1));
    expect(screen.getByRole("checkbox", { name: "Select Add the importer" })).toBeChecked();
  });

  it("clears the selection when everything started", async () => {
    // The other half of "only on full success": an implementation that never
    // clears the selection passes the test above and loses the behaviour the
    // board had.
    const onStart = jest.fn().mockResolvedValue({ fine: outcome() });
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Wire the deck importer")).toBeInTheDocument());
    await selectTile("Wire the deck importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    await waitFor(() =>
      expect(screen.getByRole("checkbox", { name: "Select Wire the deck importer" })).not.toBeChecked(),
    );
    expect(toasts()).toHaveLength(0);
  });

  it("warns without a clear action for a refusal that is not a hold", async () => {
    // The board must tell the two apart: a "not ready" answer has no clear
    // action to offer, and inventing one sends the operator to an editor that
    // changes nothing.
    const onStart = jest.fn().mockResolvedValue({
      held: outcome({ status: "not_ready", detail: "not ready: waiting", start_hold: null }),
    });
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    await selectTile("Add the importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    await waitFor(() => expect(toasts()).toHaveLength(1));
    expect(toasts()[0].message).toContain("not ready: waiting");
    expect(toasts()[0].message).not.toMatch(/add criteria|resolve conceptual/i);
  });

  it("disables the toolbar while a start is in flight", async () => {
    // AC8 slow state: "toolbar stays disabled while move/start/mark busy". The
    // same click twice is two queue entries for one ticket.
    let settle!: (value: Record<string, StartWorkOutcome>) => void;
    const onStart = jest.fn(
      () => new Promise<Record<string, StartWorkOutcome>>((resolve) => (settle = resolve)),
    );
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Wire the deck importer")).toBeInTheDocument());
    await selectTile("Wire the deck importer");
    const start = screen.getByRole("button", { name: "Start now" });
    await userEvent.click(start);

    await waitFor(() => expect(start).toBeDisabled());
    await act(async () => settle({ fine: outcome() }));
    expect(onStart).toHaveBeenCalledTimes(1);
  });
});
