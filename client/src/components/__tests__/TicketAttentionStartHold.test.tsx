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
