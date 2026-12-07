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

import fs from "node:fs";
import path from "node:path";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../../api/client";
import { createQueryClient } from "../../../../api/queryClient";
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

/**
 * lg-work-model-2935 AC7/AC8 — the refusal toast at the volume the live boards
 * actually produce, with the notice where the clamp cannot hide it.
 *
 * `.toast__message` is clipped to `max-height: 5.8em` (`ToastHost.css:77-83`).
 * MEASURED on the live board (Playwright, evidence 08294f96-8e4f-4a62-90c5-ac6522c255cf):
 * the toast content box is **258px**, not the 380px round 1's arithmetic
 * assumed; at `--fs-small` 12px x line-height 1.45 the clamp is four 17.4px
 * lines (69.6px), and ONE ~110-character refusal line wraps to about three of
 * them. `init-always-on-2` holds 36 of its 102 open items.
 *
 * So round 1's "two lines then a counted trailer" laid the trailer out at
 * 88-120px — entirely below the clip (clientHeight 70 vs scrollHeight 122).
 * Three of five refusals AND the notice of their existence were hidden: the
 * silent failure AC7 exists to remove, reproduced by the control meant to fix
 * it.
 *
 * The contract these tests pin instead:
 *
 *  - the truncation notice is the FIRST line, never the last, so it can never
 *    be the part that overflows whatever a refusal line's length turns out to
 *    be;
 *  - at most `REFUSALS_SHOWN = 1` refusal line follows it;
 *  - `.toast__message` carries `white-space: pre-line`, so the newline-joined
 *    lines render as lines rather than one run-on blob;
 *  - the UNCAPPED list goes on `copyMessage`, because `ToastHost.tsx:163`
 *    copies the toast and a capped message would make the notice's own promise
 *    false.
 */

/** The truncation notice AC7 names, rendered only when refused > shown. */
const NOTICE = (shown: number, refused: number) =>
  `${shown} of ${refused} shown — Copy message for all.`;

/** Every line of the toast the board actually pushed. */
function toastLines(): string[] {
  return toasts()[0].message.split("\n");
}

/**
 * `copyMessage` is the field AC8 adds to `Toast`/`ToastInput`. Typed here
 * rather than read off `Toast` so this suite compiles before the field lands;
 * the assertions are the contract, not the type.
 */
type WithCopyMessage = { copyMessage?: string };

function copyMessage(): string | undefined {
  return (toasts()[0] as unknown as WithCopyMessage).copyMessage;
}

/** `n` refusals, each a real hold, keyed so the id in each line is distinct. */
function heldRefusals(n: number): Record<string, StartWorkOutcome> {
  return Object.fromEntries(
    Array.from({ length: n }, (_, i) => [
      `held-${i}`,
      outcome({ status: "refused", detail: "held", start_hold: NO_CRITERIA }),
    ]),
  );
}

/**
 * Start a batch whose outcome map is the one given, with a plan node per key.
 *
 * The nodes matter: `refusalLine` resolves each outcome key to an EXTERNAL id
 * through `nodeById`/`ticketsById` and falls back to the raw UUID. A fixture
 * with no node would assert the fallback and leave the id an operator actually
 * reads untested.
 */
async function startBatch(outcomes: Record<string, StartWorkOutcome>) {
  const onStart = jest.fn().mockResolvedValue(outcomes);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <InitiativeBoard
          initiativeId={INITIATIVE}
          milestones={[milestone()]}
          nodes={[HELD, CONCEPT, FINE].map((t) => node(t.id)).concat(Object.keys(outcomes).map(node))}
          onNeedsPerson={jest.fn().mockResolvedValue(undefined)}
          onStart={onStart}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByText("Wire the deck importer")).toBeInTheDocument());
  await selectTile("Wire the deck importer");
  await userEvent.click(screen.getByRole("button", { name: "Start now" }));
  await waitFor(() => expect(toasts()).toHaveLength(1));
}

describe("AC7 — the notice comes first, and one refusal line follows it", () => {
  it("renders the notice FIRST and exactly one refusal line for a batch of 5", async () => {
    await startBatch(heldRefusals(5));

    const lines = toastLines();
    expect(lines).toHaveLength(2);
    expect(lines[0]).toBe(NOTICE(1, 5));
    expect(lines[1]).toBe(`lg-board-held-0: ${NO_CRITERIA.reasons.no_criteria} — Add criteria`);
  });

  it("puts the notice at index 0, not after the refusal lines", async () => {
    // MUTANT KILLED, and it is the one this round exists to kill: appending the
    // notice AFTER the shown lines (round 1's implementation) passes every
    // "contains the notice" and "has N lines" assertion while laying the notice
    // out at 88-120px inside a box clipped at 70px. The operator is then never
    // told that four of five refusals are missing. Order is the behaviour.
    await startBatch(heldRefusals(5));

    const lines = toastLines();
    expect(lines.findIndex((l) => l.includes("Copy message for all"))).toBe(0);
    expect(lines[lines.length - 1]).not.toMatch(/Copy message for all/);
  });

  it("shows ONE refusal line, not two", async () => {
    // MUTANT KILLED: `REFUSALS_SHOWN = 2` with the notice moved to the front
    // still overflows — two ~110-character lines are ~6 visual lines in a
    // 4-line box — so the count had to come down WITH the position. Asserted
    // as the absence of the second refusal's id rather than only as a length,
    // because a length assertion passes if the notice is dropped instead.
    await startBatch(heldRefusals(5));

    const message = toasts()[0].message;
    expect(message).toContain("lg-board-held-0");
    expect(message).not.toContain("lg-board-held-1");
  });

  it("counts the notice as shown-of-refused, not of the batch size", async () => {
    // MUTANT KILLED: `${shown} of ${ticketIds.length} shown` reads plausibly
    // and lies — 7 refusals out of a 103-item board becomes "1 of 103 shown",
    // and the operator who copies and counts 7 lines has been told the wrong
    // thing by the one control meant to stop that.
    await startBatch({ ...heldRefusals(7), fine: outcome() });

    expect(toastLines()[0]).toBe(NOTICE(1, 7));
  });

  it("renders the notice at exactly 2 refusals", async () => {
    // The boundary round 1 got wrong at a different N: with the cap at 2, a
    // 2-refusal batch rendered no notice at all and still overflowed. At
    // REFUSALS_SHOWN = 1 the notice fires from 2 upward.
    await startBatch(heldRefusals(2));

    const lines = toastLines();
    expect(lines).toHaveLength(2);
    expect(lines[0]).toBe(NOTICE(1, 2));
  });

  it("renders NO notice at exactly 1 refusal", async () => {
    // The other boundary. MUTANT KILLED: an unconditional notice renders
    // "1 of 1 shown — Copy message for all." above a list that omits nothing.
    await startBatch({ ...heldRefusals(1), fine: outcome() });

    const lines = toastLines();
    expect(lines).toHaveLength(1);
    expect(lines[0]).not.toMatch(/shown/);
    expect(toasts()[0].message).not.toMatch(/Copy message for all/);
  });

  it("keeps the surviving line a REFUSAL line, never the first outcome", async () => {
    // MUTANT KILLED: capping `Object.entries(outcome).slice(0, 1)` before
    // filtering for refusals renders a line for a ticket that started fine —
    // or, where the first outcome queued, an empty message under a title
    // claiming refusals. Interleaved on purpose, because a live batch is.
    await startBatch({
      aqueued: outcome(),
      bheld: outcome({ status: "refused", detail: "held", start_hold: NO_CRITERIA }),
      cqueued: outcome(),
      dheld: outcome({ status: "not_ready", detail: "not ready: waiting", start_hold: null }),
      eheld: outcome({ status: "refused", detail: "held", start_hold: CONCEPTUAL }),
    });

    const lines = toastLines();
    expect(lines).toHaveLength(2);
    expect(lines[0]).toBe(NOTICE(1, 3));
    expect(lines[1]).toContain("lg-board-bheld");
    expect(toasts()[0].message).not.toContain("aqueued");
  });

  it("keeps the surviving line whole — id, reason and clear action", async () => {
    // MUTANT KILLED: capping by CHARACTERS rather than by lines passes a
    // "two lines" assertion while cutting a reason mid-sentence — which is
    // exactly what the clamp was already doing invisibly.
    await startBatch(heldRefusals(5));

    expect(toastLines()[1]).toBe(
      `lg-board-held-0: ${NO_CRITERIA.reasons.no_criteria} — Add criteria`,
    );
  });

  it("titles the toast with the TRUE refused count, not the capped one", async () => {
    // MUTANT KILLED: building the title from the capped list reads "1 of N not
    // started" on a batch where seven did not start — the count is the one
    // number the operator reads before deciding whether to copy anything.
    // Only the refused half is asserted: the requested half is `ticketIds`,
    // which this harness supplies through the selection rather than the map.
    await startBatch({ ...heldRefusals(7), fine: outcome() });

    expect(toasts()[0].title).toMatch(/^7 of \d+ not started$/);
  });
});

describe("AC7 — the newlines have to render as newlines", () => {
  // The message is newline-joined, and `.toast__message` was `white-space:
  // normal`, which COLLAPSES "\n" to a space: notice and refusal ran together
  // into one blob, so "the notice is the first line" was true of the string
  // and false of the surface. jsdom lays nothing out and cannot see this, so
  // the declaration is read off the stylesheet — the same seam
  // `ToastHostAdversarial.test.tsx` uses.
  const css = fs
    .readFileSync(path.resolve(__dirname, "../../../ToastHost.css"), "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "");

  function block(selector: string): string {
    const at = css.indexOf(`${selector} {`);
    expect(at).toBeGreaterThanOrEqual(0);
    return css.slice(at, css.indexOf("}", at));
  }

  it("gives .toast__message white-space: pre-line", () => {
    expect(block(".toast__message")).toMatch(/white-space:\s*pre-line\s*;/);
  });

  it("leaves the 5.8em clamp on .toast__message exactly as it was", () => {
    // MUTANT KILLED: raising or dropping the clamp is the remedy AC7's
    // out_of_scope rejects — it is shared by every toast in the app, and it is
    // the premise the cap serves. Widening it moves the silent clip to a
    // longer message rather than removing it.
    const declarations = block(".toast__message");
    expect(declarations).toMatch(/max-height:\s*5\.8em\s*;/);
    expect(declarations).toMatch(/overflow:\s*hidden\s*;/);
  });

  it("leaves .toast__path-part's own nowrap governing inside path spans", () => {
    // MUTANT KILLED: implementing `pre-line` by setting it on a shared parent
    // rule, or by removing the path part's `nowrap`, re-opens
    // lg-external-harness-954's path-cut-mid-identifier defect.
    expect(block(".toast__path-part")).toMatch(/white-space:\s*nowrap\s*;/);
  });
});

describe("AC8 — the clipboard carries the whole list", () => {
  it("puts every refusal line on copyMessage, uncapped", async () => {
    // Without this the notice is a false statement: `ToastHost` copies the
    // toast, so a capped message means Copy hands back the one line already on
    // screen.
    await startBatch(heldRefusals(5));

    const full = copyMessage();
    expect(full).toBeDefined();
    expect(full!.split("\n")).toHaveLength(5);
    expect(full).toContain("lg-board-held-4");
  });

  it("never puts the NOTICE line on copyMessage", async () => {
    // MUTANT KILLED: `copyMessage: shown.concat(rest).join("\n")`, or building
    // the copy list after the notice is unshifted onto the same array, pastes
    // "1 of 5 shown — Copy message for all." into the operator's clipboard. The
    // notice describes the toast; it does not belong to the list.
    await startBatch(heldRefusals(5));

    expect(copyMessage()).not.toMatch(/Copy message for all/);
    expect(copyMessage()!.split("\n")[0]).toBe(
      `lg-board-held-0: ${NO_CRITERIA.reasons.no_criteria} — Add criteria`,
    );
  });

  it("leaves copyMessage carrying the list even when nothing was capped", async () => {
    // MUTANT KILLED: setting `copyMessage` only on the capped branch leaves
    // `ToastHost` falling back to `message`, which is correct today and silently
    // stops being correct the moment the cap moves.
    await startBatch({ ...heldRefusals(1), fine: outcome() });

    expect(copyMessage()?.split("\n")).toHaveLength(1);
  });

  it("does not cap copyMessage at some other number", async () => {
    // MUTANT KILLED: a shared constant used for both, or `slice(0, 4)` on the
    // copy list, hides 32 of 36 refusals from the one route that was supposed
    // to carry them.
    await startBatch(heldRefusals(9));

    expect(copyMessage()!.split("\n")).toHaveLength(9);
    expect(toastLines()).toHaveLength(2);
  });

  it("announces itself as a warning in a live region", async () => {
    // AC8: tone warning, `role="alert"` (ToastHost.tsx:144). A refusal nobody
    // is told about is the silent failure this toast exists to prevent.
    await startBatch(heldRefusals(5));

    expect(toasts()[0].tone).toBe("warning");
  });
});

describe("AC11 — a Start now that fails outright", () => {
  it("keeps the selection and reports through its own mutation toast", async () => {
    // Not a refusal: the call itself threw. `meta.errorTitle` is "Start work"
    // and `suppressErrorToast` is false, so the mutation cache reports it — and
    // the selection stays, because nothing started and the operator's retry
    // needs the same tiles ticked.
    const onStart = jest.fn().mockRejectedValue(new Error("the dispatcher is down"));
    const client = createQueryClient();
    render(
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

    await waitFor(() => expect(screen.getByText("Add the importer")).toBeInTheDocument());
    await selectTile("Add the importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    await waitFor(() => expect(toasts()).toHaveLength(1));
    expect(toasts()[0].title).toMatch(/^Start work/);
    expect(toasts()[0].message).toContain("the dispatcher is down");
    expect(screen.getByRole("checkbox", { name: "Select Add the importer" })).toBeChecked();
  });
});

describe("AC5 — the tile's clear action on the keyboard", () => {
  it("is a real button in the tab order, not a div with an onClick", async () => {
    // A `<div onClick>` renders identically and is reachable by neither a
    // keyboard nor an agent reading the accessibility tree.
    renderBoard();

    const action = await screen.findByRole("button", { name: /add criteria.*Add the importer/i });
    action.focus();
    expect(document.activeElement).toBe(action);
    expect(action.tagName).toBe("BUTTON");
    expect(action).not.toBeDisabled();
  });

  it("opens the dialog in EDIT mode, never a read-only peek", async () => {
    // MUTANT KILLED: `peekTicket(ticket.id)` sets the same `ticketId` and
    // passes the existing "opens the criteria editor for the tile's own ticket"
    // assertion while landing the operator on a read-only pane, two clicks
    // short of the write the hold promised.
    renderBoard();

    await userEvent.click(
      await screen.findByRole("button", { name: /add criteria.*Add the importer/i }),
    );

    expect(useTicketPeekStore.getState().peek).toMatchObject({ ticketId: "held", edit: true });
  });

  it("adds no disabled state to the clear action — it is a navigation", async () => {
    // AC9: the clear action is not a write, so it never goes busy. A disabled
    // "Add criteria" on a tile is a dead end with nothing explaining it.
    let settle!: (value: Record<string, StartWorkOutcome>) => void;
    const onStart = jest.fn(
      () => new Promise<Record<string, StartWorkOutcome>>((resolve) => (settle = resolve)),
    );
    renderBoard(onStart);

    await waitFor(() => expect(screen.getByText("Wire the deck importer")).toBeInTheDocument());
    await selectTile("Wire the deck importer");
    await userEvent.click(screen.getByRole("button", { name: "Start now" }));

    const action = await screen.findByRole("button", { name: /add criteria.*Add the importer/i });
    await waitFor(() => expect(screen.getByRole("button", { name: "Start now" })).toBeDisabled());
    expect(action).not.toBeDisabled();
    await act(async () => settle({ fine: outcome() }));
  });
});
