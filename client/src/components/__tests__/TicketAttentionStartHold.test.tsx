/**
 * lg-work-model-2853 R5 (AC5, AC9, AC11) — the ticket page's answer to "why
 * won't this piece start, and what clears that hold?"
 *
 * `TicketAttention.tsx:106` returns null before rendering anything unless one
 * of its conditions holds (a block, a run failure, monitor findings, a wait, or
 * not-on-base). A `start_hold` that is not part of that condition renders
 * nothing at all on exactly the tickets this ticket exists for: a criteria-less
 * leaf has no block, no findings and nothing to wait on. That trap is the first
 * test here, and it is the one every other assertion in this file depends on.
 *
 * AC9 pins the styling as well as the content: one `attn-row--wait` like
 * Waiting on, "never bad/BLOCKED styling", because a hold is a refusal and not
 * a block (binding decision 4) and `attn-row--bad` would put 90 healthy
 * tickets into the red state an operator reads as a failure.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { TicketDetail } from "../../api/client";
import type { StartHold } from "../../api/types";
import { useResolveConceptualStore } from "../../state/resolveConceptualStore";
import { useTicketPeekStore } from "../../state/ticketPeekStore";
import { TicketAttention } from "../TicketAttention";
import { TicketPeekHost } from "../TicketPeekHost";

const monitorFindings = jest.fn();
const ticketFetch = jest.fn();

jest.mock("../../api/client", () => ({
  api: {
    monitorFindings: (ticketId: string) => monitorFindings(ticketId),
    ticket: (ticketId: string) => ticketFetch(ticketId),
    updateTicket: jest.fn(),
  },
}));
jest.mock("../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../lib/useAppNavigation"),
  navigateToTicketTab: jest.fn(),
}));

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

const BOTH: StartHold = {
  codes: ["conceptual", "no_criteria"],
  reasons: {
    conceptual: "It is still conceptual: the approach has not been tried.",
    no_criteria: "It has no success criteria, so nothing says when it is done.",
  },
  clear_action: "resolve_conceptual",
};

/** A healthy ticket: nothing else on this strip has anything to say about it. */
function ticket(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return {
    id: "t1",
    external_id: "lg-work-model-2853",
    title: "Runnable is derived",
    state: "backlog",
    blocking_issues: "",
    block_kind: null,
    blocked_on: null,
    waiting_on: [],
    dependencies: [],
    start_hold: null,
    ...overrides,
  } as TicketDetail;
}

function renderStrip(detail = ticket(), hasRunErrors = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TicketAttention ticket={detail} hasRunErrors={hasRunErrors} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  monitorFindings.mockResolvedValue([]);
  useTicketPeekStore.getState().close();
  useResolveConceptualStore.getState().close();
});

function strip() {
  return screen.getByRole("region", { name: "Needs attention" });
}

/** The hold rows only, in document order — AC9 pins their order. */
function holdRows(): HTMLElement[] {
  return Array.from(strip().querySelectorAll(".attn-row--wait")).filter((row) =>
    /No criteria|Conceptual/.test(row.textContent ?? ""),
  ) as HTMLElement[];
}

describe("the early-return trap", () => {
  it("renders the strip for a hold when nothing else on it has anything to say", async () => {
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    await waitFor(() => expect(strip()).toBeInTheDocument());
    expect(screen.getByText(/no success criteria/i)).toBeInTheDocument();
  });

  it("renders nothing at all when there is no hold and nothing else", async () => {
    // AC9 empty state. Also the control for the test above: without it, an
    // implementation that always renders the section passes the first test.
    const { container } = renderStrip(ticket());

    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe("the row AC9 specifies", () => {
  it("labels the no_criteria code and shows its reason", async () => {
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    const [row] = await waitFor(() => {
      const rows = holdRows();
      expect(rows).toHaveLength(1);
      return rows;
    });
    expect(within(row).getByText("No criteria")).toBeInTheDocument();
    expect(row).toHaveTextContent(NO_CRITERIA.reasons.no_criteria!);
  });

  it("labels the conceptual code and shows its reason", async () => {
    renderStrip(ticket({ start_hold: CONCEPTUAL }));

    const [row] = await waitFor(() => {
      const rows = holdRows();
      expect(rows).toHaveLength(1);
      return rows;
    });
    expect(within(row).getByText("Conceptual")).toBeInTheDocument();
    expect(row).toHaveTextContent(CONCEPTUAL.reasons.conceptual!);
  });

  it("never uses the blocked styling", async () => {
    // Binding decision 4: a hold is a refusal, not a block. `attn-row--bad` is
    // the tone the strip uses for a failure, and a hold firing on 90 open
    // tickets in that tone reads as 90 broken tickets.
    renderStrip(ticket({ start_hold: BOTH }));

    await waitFor(() => expect(holdRows()).toHaveLength(2));
    expect(strip().querySelector(".attn-row--bad")).toBeNull();
  });

  it("puts conceptual first and no_criteria second", async () => {
    // AC9: "conceptual first, then no_criteria". The resolution is the step
    // that comes first in the work, and a Set or an object-key iteration would
    // land either order on a different engine.
    renderStrip(ticket({ start_hold: BOTH }));

    const rows = await waitFor(() => {
      const found = holdRows();
      expect(found).toHaveLength(2);
      return found;
    });
    expect(rows[0]).toHaveTextContent("Conceptual");
    expect(rows[1]).toHaveTextContent("No criteria");
  });

  it("renders a reason per code, not one shared sentence", async () => {
    // The server sends one reason per code (binding decision 3). A row that
    // renders `reasons[codes[0]]` for both shows the wrong explanation under
    // "No criteria" — and both rows pass a "the reason is on screen" check.
    renderStrip(ticket({ start_hold: BOTH }));

    const rows = await waitFor(() => {
      const found = holdRows();
      expect(found).toHaveLength(2);
      return found;
    });
    expect(rows[0]).toHaveTextContent(BOTH.reasons.conceptual!);
    expect(rows[1]).toHaveTextContent(BOTH.reasons.no_criteria!);
    expect(rows[0]).not.toHaveTextContent(BOTH.reasons.no_criteria!);
  });

  it("keeps the hold beside a real block rather than replacing it", async () => {
    // A blocked ticket can also be criteria-less. The two are different facts
    // with different owners, and an `else if` chain would hide whichever lost.
    renderStrip(
      ticket({ start_hold: NO_CRITERIA, state: "blocked", blocking_issues: "a gate failed" }),
    );

    await waitFor(() => expect(holdRows()).toHaveLength(1));
    expect(strip()).toHaveTextContent("a gate failed");
  });
});

describe("the clear action", () => {
  it("offers Add criteria for add_criteria and opens that ticket's criteria editor", async () => {
    // AC7: add_criteria opens the TicketDetailsModal criteria editor FOR THAT
    // TICKET — `peekTicket` is the existing seam, and the id it carries is the
    // half a hardcoded `open()` gets wrong.
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    const action = await screen.findByRole("button", { name: /add criteria/i });
    await userEvent.click(action);

    expect(useTicketPeekStore.getState().peek?.ticketId).toBe("t1");
  });

  it("offers Resolve conceptual for resolve_conceptual and opens that modal", async () => {
    renderStrip(ticket({ start_hold: CONCEPTUAL }));

    const action = await screen.findByRole("button", { name: /resolve conceptual/i });
    await userEvent.click(action);

    expect(useResolveConceptualStore.getState().ticketId).toBe("t1");
  });

  it("offers exactly one clear action when both codes are held", async () => {
    // Binding decision 3: ONE clear_action, and it is resolve_conceptual when
    // conceptual is present. Two buttons would send the operator to the criteria
    // editor on a piece whose conceptual flag is what stands in the way.
    renderStrip(ticket({ start_hold: BOTH }));

    await waitFor(() => expect(holdRows()).toHaveLength(2));
    expect(screen.getByRole("button", { name: /resolve conceptual/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add criteria/i })).toBeNull();
  });

  it("is reachable from the keyboard under the Needs attention section", async () => {
    // AC9 keyboard: "actions tab-reachable under section aria-label='Needs
    // attention'". A `<div onClick>` renders identically and is reachable by
    // nothing — neither a keyboard nor an agent reading the accessibility tree.
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    const action = await screen.findByRole("button", { name: /add criteria/i });
    expect(strip()).toContainElement(action);

    await userEvent.tab();
    await waitFor(() => expect(document.activeElement).toBe(action));
  });

  it("offers no Start anyway for a hold", async () => {
    // AC7: "No 'Start anyway' for start_hold". The prerequisite hold HAS one
    // (`ignore_prerequisites`), so copying that row is the likely mistake —
    // and a start past a missing criterion starts work with no definition of
    // done, which is the thing being refused.
    renderStrip(ticket({ start_hold: BOTH }));

    await waitFor(() => expect(holdRows()).toHaveLength(2));
    expect(screen.queryByRole("button", { name: /start anyway/i })).toBeNull();
  });
});

describe("the degenerate payloads a server change can produce", () => {
  it("renders no hold row for an empty codes list", async () => {
    // The server sends null for "no hold" (binding decision 3), but a read model
    // that always builds a StartHold sends `codes: []`. Rendering a labelled row
    // with no code and no reason is worse than rendering nothing.
    const { container } = renderStrip(
      ticket({ start_hold: { codes: [], reasons: {}, clear_action: "add_criteria" } }),
    );

    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(container.querySelector(".attn-row--wait")).toBeNull();
  });

  it("still renders the labelled row when a reason is missing", async () => {
    // A hold with no reason is a server defect, not a reason to show the
    // operator nothing: the label and the clear action are still the answer to
    // "what clears this?", and swallowing the row hides the defect too.
    renderStrip(ticket({ start_hold: { ...NO_CRITERIA, reasons: {} } }));

    await waitFor(() => expect(holdRows()).toHaveLength(1));
    expect(screen.getByRole("button", { name: /add criteria/i })).toBeInTheDocument();
  });
});

/**
 * AC7 and AC11 name where the clear action lands, not just which store it
 * calls. "Add criteria" has to put the criteria editor in front of the
 * operator: that is the whole of the hold's promise — it says why the piece
 * will not start and offers the one control that ends it.
 *
 * The test above this one asserts `peekTicket` was called with the right id,
 * which is half the contract and passes against a dialog that shows the
 * ticket's description read-only. So this one mounts the host that peek opens
 * and looks for the editor itself.
 */
describe("where Add criteria lands", () => {
  it("puts the criteria editor on screen, not a read-only peek", async () => {
    const detail = ticket({ start_hold: NO_CRITERIA, acceptance_criteria: [] });
    ticketFetch.mockResolvedValue(detail);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TicketAttention ticket={detail} hasRunErrors={false} />
          <TicketPeekHost />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await userEvent.click(await screen.findByRole("button", { name: /add criteria/i }));

    // `+ Add criterion` belongs to TicketCriteriaEditor alone; the read-only
    // TicketCriteriaView has no such control. AC11: the action reuses that
    // editor, and an empty one keeps "No acceptance criteria yet.".
    expect(await screen.findByRole("button", { name: /add criterion/i })).toBeInTheDocument();
  });
});

/**
 * lg-work-model-2935 AC1/AC2/AC3/AC5/AC10 — what the operator meets after
 * pressing the hold's one control.
 *
 * The describe above proves the editor arrives. These prove it is the ONLY
 * criteria surface in the dialog, that an empty one reads as empty rather than
 * broken, that the keyboard can drive the whole round trip, and that the hold
 * row is a function of the server's read and nothing else.
 *
 * All of it goes through the real `TicketPeekHost` → `useTicketDetailsEditor` →
 * `TicketDetailsModal` chain. A test that rendered `TicketDetailsModal` with
 * `openInEditMode` directly would assert the modal and skip the seam the clear
 * action actually uses.
 */

const EDITOR_EMPTY = "No acceptance criteria yet.";
const READ_MODE_EMPTY = "No acceptance criteria yet. Edit the ticket to add some.";
const EDITOR_HINT = "Enter adds a criterion below; Backspace on an empty one removes it.";

function heldTicket(over: Partial<TicketDetail> = {}): TicketDetail {
  return ticket({
    start_hold: NO_CRITERIA,
    acceptance_criteria: [],
    checked_acceptance_criteria: [],
    revision: 1,
    ...over,
  });
}

/** The strip and the dialog host it opens, as AppLayout mounts them. */
function renderWithPeekHost(detail: TicketDetail) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TicketAttention ticket={detail} hasRunErrors={false} />
        <TicketPeekHost />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const rerenderWith = (next: TicketDetail) =>
    view.rerender(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TicketAttention ticket={next} hasRunErrors={false} />
          <TicketPeekHost />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  return { ...view, rerenderWith };
}

async function clickAddCriteria() {
  const action = await screen.findByRole("button", { name: /add criteria/i });
  await userEvent.click(action);
  return action;
}

describe("AC1 — one criteria editor, and no read-only view beside it", () => {
  it("renders exactly one Acceptance Criteria card, the editor's", async () => {
    // `TicketCriteriaEditor` and `TicketCriteriaView` both render a
    // `state-label` reading "Acceptance Criteria", and `TicketDetailsModal`'s
    // editing (:442) and read (:482) branches are mutually exclusive. Counting
    // that label is what tells a branch from a both: two cards would mean the
    // operator reads one list and edits another.
    const detail = heldTicket({ acceptance_criteria: ["an existing criterion"] });
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
    expect(screen.getAllByText("Acceptance Criteria")).toHaveLength(1);
  });

  it("puts the stored criterion in an editable field, not a read-only label", async () => {
    // MUTANT KILLED: opening in READ mode renders one Acceptance Criteria card
    // too — the view's — so the count above passes against a dialog with no
    // editor in it at all. The editable field is what distinguishes them.
    const detail = heldTicket({ acceptance_criteria: ["an existing criterion"] });
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    const field = await screen.findByLabelText("Criterion 1");
    expect(field).toHaveValue("an existing criterion");
    expect(field.tagName).toBe("TEXTAREA");
  });

  it("renders no second editor anywhere in the dialog", async () => {
    // One "+ Add criterion" means one editor. A dialog that mounted the editor
    // twice (a stray `TicketEditForm` beside the branch) would render two
    // controls that write to two drafts, and whichever the operator did not use
    // would silently win the save.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    expect(await screen.findAllByRole("button", { name: /add criterion/i })).toHaveLength(1);
  });
});

describe("AC2 — the empty state of an editor opened on a piece with no criteria", () => {
  it("renders the editor's own empty string, exactly", async () => {
    // `getByText` with a string matches the WHOLE normalised text, which is the
    // point: the editor's string (`TicketCriteriaChecklist.tsx:146`) is a
    // PREFIX of the read-mode one (:40), so a substring matcher — `/no
    // acceptance criteria yet/i` — passes against the wrong component and
    // reports a read-only pane as the editor.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    expect(await screen.findByText(EDITOR_EMPTY)).toBeInTheDocument();
    expect(screen.queryByText(READ_MODE_EMPTY)).toBeNull();
  });

  it("says it with no error styling and no var(--red)", async () => {
    // "0 criteria" is the legitimate state of the exact piece this hold fires
    // on. An empty state that looks like a failure tells 103 of 2,260 open
    // leaves that something went wrong.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    const empty = await screen.findByText(EDITOR_EMPTY);
    expect(empty).toHaveClass("modal-hint", "ticket-empty-hint");
    expect(empty.getAttribute("style") ?? "").not.toContain("--red");
    expect(empty.closest('[role="alert"]')).toBeNull();
  });

  it("offers + Add criterion and the keyboard hint, both live", async () => {
    // The two affordances that make the empty state actionable rather than a
    // statement. A disabled Add on a piece holding ZERO criteria would be the
    // cap refusal firing at the bottom of its range.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    const add = await screen.findByRole("button", { name: /add criterion/i });
    expect(add).toBeEnabled();
    expect(screen.getByText(EDITOR_HINT)).toBeInTheDocument();
  });

  it("adds the first criterion on + Add criterion, replacing the empty string", async () => {
    // MUTANT KILLED: a button rendered but wired to nothing leaves every
    // assertion above true and the empty state permanent.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();
    await userEvent.click(await screen.findByRole("button", { name: /add criterion/i }));

    expect(await screen.findByLabelText("Criterion 1")).toBeInTheDocument();
    expect(screen.queryByText(EDITOR_EMPTY)).toBeNull();
  });
});

describe("AC4 — the clear action's target", () => {
  it("opens the dialog in EDIT mode for that row's own ticket", async () => {
    // MUTANT KILLED: `peekTicket(ticketId)` sets the same `ticketId` and passes
    // the existing "opens that ticket's criteria editor" assertion while
    // landing the operator on a read-only pane — two clicks short of the write
    // the hold promised. `edit: true` is the whole difference.
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    await clickAddCriteria();

    expect(useTicketPeekStore.getState().peek).toMatchObject({ ticketId: "t1", edit: true });
  });

  it("carries the row's id, not a hardcoded or stale one", async () => {
    renderStrip(ticket({ id: "another-piece", start_hold: NO_CRITERIA }));

    await clickAddCriteria();

    expect(useTicketPeekStore.getState().peek?.ticketId).toBe("another-piece");
  });
});

describe("AC5 — the keyboard round trip", () => {
  it("takes focus into the dialog panel when the clear action opens it", async () => {
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();

    const dialog = await screen.findByRole("dialog");
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
  });

  it("backs Escape out exactly one level: editor first, then the dialog", async () => {
    // `TicketDetailsModal.tsx:232-245`. One press must not take both, or an
    // operator dismissing the editor loses the dialog they were reading.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();
    await screen.findByRole("button", { name: /add criterion/i });

    await userEvent.keyboard("{Escape}");

    // Out of the editor, still in the dialog: the read-mode criteria card is
    // what proves which level was left.
    await waitFor(() => expect(screen.queryByRole("button", { name: /add criterion/i })).toBeNull());
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText(READ_MODE_EMPTY)).toBeInTheDocument();

    await userEvent.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("returns focus to the clear-action button that opened it", async () => {
    // `useDialogFocusTrap.ts:158,233-234` captures the opener and refocuses it.
    // Without it the keyboard operator is dropped at the top of the document
    // and has to tab back through the whole page to the row they were on.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    const action = await clickAddCriteria();
    await screen.findByRole("dialog");

    await userEvent.click(screen.getByRole("button", { name: "Close ticket details" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(document.activeElement).toBe(action));
  });

  it("names the attention row's action by the action alone", async () => {
    // The board tile qualifies its name with the ticket title because a board
    // holds dozens of tiles (AC5); this strip is one ticket's own page, where
    // the title would be noise read aloud on every row.
    renderStrip(ticket({ start_hold: NO_CRITERIA }));

    const action = await screen.findByRole("button", { name: "Add criteria" });
    expect(action).toBeInTheDocument();
  });
});

describe("AC10 — the dialog while the ticket is still loading", () => {
  /** A fetch that never settles: the loading state, held open. */
  function renderLoading() {
    ticketFetch.mockReturnValue(new Promise(() => {}));
    return renderWithPeekHost(heldTicket());
  }

  it("says what it is doing in the body, with Loading... as the title", async () => {
    renderLoading();

    await clickAddCriteria();

    expect(await screen.findByText("Loading ticket details…")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("Loading...");
  });

  it("uses no spinner and no skeleton", async () => {
    // AC10 names the text deliberately: the dialog's wait is one request and
    // its shape is not known until it answers, so a skeleton would be a lie
    // about the layout and a spinner says less than the sentence does.
    const { container } = renderLoading();

    await clickAddCriteria();

    await screen.findByText("Loading ticket details…");
    expect(container.querySelector('[aria-busy="true"]')).toBeNull();
    expect(container.querySelector('[class*="skeleton"]')).toBeNull();
    expect(container.querySelector('[class*="spinner"]')).toBeNull();
  });

  it("keeps the close control and Escape live, and nothing else", async () => {
    renderLoading();

    await clickAddCriteria();
    await screen.findByText("Loading ticket details…");

    const dialog = screen.getByRole("dialog");
    expect(screen.getByRole("button", { name: "Close ticket details" })).toBeEnabled();
    // No editor, no Edit, no Save: there is nothing loaded to act on.
    expect(screen.queryByRole("button", { name: /add criterion/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /save changes/i })).toBeNull();
    expect(within(dialog).queryByRole("button", { name: /^edit$/i })).toBeNull();

    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("adds no loading state to the hold row itself", async () => {
    // AC10: the hold arrives ON the ticket read model, so the row paints with
    // the data. A row with its own pending state would flash on every poll.
    renderLoading();

    await clickAddCriteria();

    expect(holdRows()).toHaveLength(1);
    expect(holdRows()[0].getAttribute("aria-busy")).toBeNull();
    expect(holdRows()[0]).toHaveTextContent(NO_CRITERIA.reasons.no_criteria!);
  });
});

describe("AC3 — the row goes away only because the server said so", () => {
  it("keeps the hold row after the clear action is pressed", async () => {
    // Nothing is cleared optimistically. The hold is derived server-side, and a
    // save can be refused, or trim a whitespace criterion back to none — so
    // pressing "Add criteria" must not itself un-hold the piece.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    renderWithPeekHost(detail);

    await clickAddCriteria();
    await screen.findByRole("dialog");

    expect(holdRows()).toHaveLength(1);
  });

  it("keeps the row when the refetched read still carries no_criteria", async () => {
    // MUTANT KILLED: holding "the operator dealt with this" in component state
    // passes every green render test here and hides a live hold the moment the
    // save did not land.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    const { rerenderWith } = renderWithPeekHost(detail);

    await clickAddCriteria();
    rerenderWith(heldTicket({ revision: 2 }));

    await waitFor(() => expect(holdRows()).toHaveLength(1));
  });

  it("drops the row when the refetched read comes back with no hold", async () => {
    // The other half, and the control for the test above: an implementation
    // that never drops the row passes it while leaving a cleared hold on screen
    // for good.
    const detail = heldTicket();
    ticketFetch.mockResolvedValue(detail);
    const { rerenderWith } = renderWithPeekHost(detail);

    await waitFor(() => expect(holdRows()).toHaveLength(1));
    rerenderWith(heldTicket({ revision: 2, start_hold: null, acceptance_criteria: ["one"] }));

    // The whole strip goes with it: a cleared hold was the only thing this
    // piece had to say, so `queryByRole` rather than `holdRows()`, which reads
    // through a section that is now correctly absent.
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Needs attention" })).toBeNull(),
    );
    expect(screen.queryByText(NO_CRITERIA.reasons.no_criteria!)).toBeNull();
  });
});
