/**
 * lg-work-model-2853 R5 (AC10) — the Resolve conceptual modal.
 *
 * Three fields is a form, and a form opens in a modal (CLAUDE.md, "Forms and
 * imports open in a modal"): one focus trap, one Escape, one footer, and the
 * page behind it keeps answering its own question. Out of scope here, and
 * stated in AC10: a full work-model field editor.
 *
 * The modal is the slow path of this whole ticket — clearing the conceptual
 * flag is the recorded "resolved" moment, and it is refused unless four
 * conditions hold — so most of what is pinned below is what happens when the
 * server says no: the fields survive, the reason is inline AND in a toast, and
 * Escape still works.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { api } from "../../api/client";
import type { TicketDetail } from "../../api/client";
import { ApiError } from "../../api/http";
import { useToastStore } from "../../state/toastStore";
import { ResolveConceptualModal } from "../ResolveConceptualModal";

jest.mock("../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

function piece(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return {
    id: "t1",
    external_id: "lg-work-model-2853",
    title: "Shape the importer",
    state: "backlog",
    is_conceptual: true,
    estimate_low_cycles: 2,
    estimate_high_cycles: 5,
    baseline_estimate_cycles: null,
    acceptance_criteria: ["It imports a deck"],
    blocking_issues: "",
    ...overrides,
  } as TicketDetail;
}

function renderModal(ticket = piece(), onClose = jest.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const result = render(
    <QueryClientProvider client={client}>
      <button type="button">the opener</button>
      <ResolveConceptualModal ticket={ticket} isOpen onClose={onClose} />
    </QueryClientProvider>,
  );
  return { ...result, client, onClose };
}

function dialog() {
  return screen.getByRole("dialog");
}

/** Fill the form the way the operator does, by visible label. */
async function fill({ kind = "ticket", id = "lg-work-model-2847", cycles = "3" } = {}) {
  await userEvent.selectOptions(screen.getByLabelText(/reference kind/i), kind);
  await userEvent.clear(screen.getByLabelText(/reference id/i));
  await userEvent.type(screen.getByLabelText(/reference id/i), id);
  await userEvent.clear(screen.getByLabelText(/baseline estimate/i));
  await userEvent.type(screen.getByLabelText(/baseline estimate/i), cycles);
}

function submit() {
  return screen.getByRole("button", { name: "Clear conceptual" });
}

beforeEach(() => {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
  mockApi.setTicketConceptual = jest.fn().mockResolvedValue(piece({ is_conceptual: false }));
});

describe("the shape AC10 specifies", () => {
  it("is a dialog titled Resolve conceptual with a Clear conceptual submit", async () => {
    renderModal();

    expect(dialog()).toHaveAccessibleName("Resolve conceptual");
    expect(submit()).toBeInTheDocument();
  });

  it("labels every field visibly rather than by placeholder", () => {
    // AC10 keyboard: "visible labels (not placeholder-only)". A placeholder
    // disappears the moment anything is typed and is not a label to a screen
    // reader or to an agent reading the accessibility tree.
    renderModal();

    for (const field of [
      screen.getByLabelText(/reference kind/i),
      screen.getByLabelText(/reference id/i),
      screen.getByLabelText(/baseline estimate/i),
    ]) {
      const label = document.querySelector(`label[for="${field.id}"]`);
      expect(label).not.toBeNull();
      expect(label).toHaveTextContent(/\S/);
    }
  });

  it("shows the piece's own estimate range beside the baseline field", async () => {
    // AC10: the baseline "must sit in the piece's shown estimate range". The
    // range is per piece, so a form that does not show it asks the operator to
    // guess and then refuses them — the server's bound is [2, 5] here.
    renderModal(piece({ estimate_low_cycles: 2, estimate_high_cycles: 5 }));

    expect(dialog()).toHaveTextContent(/2/);
    expect(dialog()).toHaveTextContent(/5/);
  });

  it("offers both reference kinds and nothing else", async () => {
    // Binding decision 5: exactly `ticket` and `artifact`; any other shape is
    // refused on clear, so a third option would only ever produce a 400.
    renderModal();

    const kinds = Array.from(
      screen.getByLabelText(/reference kind/i).querySelectorAll("option"),
    ).map((option) => (option as HTMLOptionElement).value);

    expect(kinds.filter(Boolean).sort()).toEqual(["artifact", "ticket"]);
  });

  it("offers no work-model field editor", async () => {
    // AC10: "Out of scope: full work-model field editor." The risk parts and
    // the estimate bounds are editable elsewhere; offering them here makes the
    // resolution a bulk edit and the refusal unexplainable.
    renderModal();

    expect(screen.queryByLabelText(/risk (cause|effect|impact)/i)).toBeNull();
    expect(screen.queryByLabelText(/estimate (low|high)/i)).toBeNull();
  });
});

describe("submitting", () => {
  it("sends the discriminated reference and the baseline", async () => {
    // Binding decision 5: the payload is `{kind, ticket_id}` — not a bare
    // string and not both id fields, either of which the server refuses.
    renderModal();

    await fill({ kind: "ticket", id: "lg-work-model-2847", cycles: "3" });
    await userEvent.click(submit());

    await waitFor(() => expect(mockApi.setTicketConceptual).toHaveBeenCalledTimes(1));
    expect(mockApi.setTicketConceptual).toHaveBeenCalledWith("t1", {
      is_conceptual: false,
      validation_reference: { kind: "ticket", ticket_id: "lg-work-model-2847" },
      baseline_estimate_cycles: 3,
    });
  });

  it("sends artifact_id when the kind is artifact", async () => {
    // The discriminator decides which id field is sent. One implementation
    // sends `ticket_id` for both kinds and passes the test above.
    renderModal();

    await fill({ kind: "artifact", id: "00000000-0000-4000-8000-000000000001", cycles: "4" });
    await userEvent.click(submit());

    await waitFor(() => expect(mockApi.setTicketConceptual).toHaveBeenCalledTimes(1));
    expect(mockApi.setTicketConceptual.mock.calls[0][1]).toEqual({
      is_conceptual: false,
      validation_reference: {
        kind: "artifact",
        artifact_id: "00000000-0000-4000-8000-000000000001",
      },
      baseline_estimate_cycles: 4,
    });
  });

  it("sends the baseline as a number, not as the typed string", async () => {
    // `baseline_estimate_cycles: "3"` fails the server's range comparison or,
    // worse, passes it as a string compare ("10" < "5"). Pinned because the
    // field is a text input in every browser that does not support `number`.
    renderModal();

    await fill({ cycles: "3" });
    await userEvent.click(submit());

    await waitFor(() => expect(mockApi.setTicketConceptual).toHaveBeenCalled());
    expect(typeof mockApi.setTicketConceptual.mock.calls[0][1].baseline_estimate_cycles).toBe(
      "number",
    );
  });

  it("toasts, closes and refetches the ticket on success", async () => {
    // AC10 success: "toast, close, refetch, hold clears". Without the refetch
    // the strip keeps showing a hold that is gone, which reads as a refusal
    // that did nothing.
    const { onClose, client } = renderModal();
    const invalidate = jest.spyOn(client, "invalidateQueries");

    await fill();
    await userEvent.click(submit());

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(useToastStore.getState().toasts).toHaveLength(1);
    expect(invalidate).toHaveBeenCalled();
  });

  it("refuses to submit an empty form without calling the server", async () => {
    // The server refuses an empty reference anyway (binding decision 5:
    // "empty/null means unset"), but a round trip to learn that reads as a
    // broken submit and spends a write transaction.
    renderModal();

    await userEvent.click(submit());

    expect(mockApi.setTicketConceptual).not.toHaveBeenCalled();
  });
});

describe("the slow path", () => {
  it("disables the submit as Clearing… and cannot double-submit", async () => {
    // AC10 slow: "submit disabled as 'Clearing…', no double-submit". Two
    // submits are two clears, and the second records a second resolution event
    // for a transition that happened once.
    let settle!: (value: TicketDetail) => void;
    // The arity has to match the mocked signature; neither argument is read.
    mockApi.setTicketConceptual = jest.fn(
      (..._args: Parameters<typeof api.setTicketConceptual>) =>
        new Promise<TicketDetail>((resolve) => (settle = resolve)),
    );
    renderModal();

    await fill();
    await userEvent.click(submit());

    const pending = await screen.findByRole("button", { name: /clearing/i });
    expect(pending).toBeDisabled();
    await userEvent.click(pending);
    expect(mockApi.setTicketConceptual).toHaveBeenCalledTimes(1);

    settle(piece({ is_conceptual: false }));
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
  });
});

describe("when the server refuses", () => {
  function refuse(detail: string) {
    mockApi.setTicketConceptual = jest.fn().mockRejectedValue(new ApiError(400, detail, detail));
  }

  it("keeps the fields, shows the reason inline and toasts it", async () => {
    // AC10 error: "refuse keeps fields + inline reason + toast". The four
    // conditions are not all visible in the form, so the server's sentence IS
    // the instruction — and a modal that clears itself on refusal makes the
    // operator retype a reference they had right.
    refuse("estimate 42 is outside the range [2, 5]");
    renderModal();

    await fill({ id: "lg-work-model-2847", cycles: "42" });
    await userEvent.click(submit());

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
    expect(dialog()).toHaveTextContent(/outside the range/i);
    expect(screen.getByLabelText(/reference id/i)).toHaveValue("lg-work-model-2847");
    expect(screen.getByLabelText(/baseline estimate/i)).toHaveValue(42);
  });

  it("stays open after a refusal", async () => {
    // The mirror of the success case: closing on a rejected mutation loses the
    // reason the operator needs and the fields they typed.
    refuse("validation reference must name a done ticket");
    const { onClose } = renderModal();

    await fill();
    await userEvent.click(submit());

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
    expect(onClose).not.toHaveBeenCalled();
    expect(dialog()).toBeInTheDocument();
  });

  it("still closes on Escape after a refusal", async () => {
    // AC10: "Escape still closes". `ModalShell` takes `onDismiss: undefined`
    // while a save is in flight, and a failed save that never clears its
    // pending flag leaves the dialog un-dismissable — a trapped operator.
    refuse("validation reference must name a done ticket");
    const { onClose } = renderModal();

    await fill();
    await userEvent.click(submit());
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));

    await userEvent.keyboard("{Escape}");

    expect(onClose).toHaveBeenCalled();
  });

  it("re-enables the submit so the corrected form can be sent", async () => {
    refuse("estimate 42 is outside the range [2, 5]");
    renderModal();

    await fill({ cycles: "42" });
    await userEvent.click(submit());
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));

    await waitFor(() => expect(submit()).toBeEnabled());
  });
});

describe("keyboard and focus", () => {
  it("moves focus into the first field when it opens", async () => {
    // AC10 keyboard: "focus trap to first field". Opening a dialog that leaves
    // focus on the page behind it means the first keystroke goes to the board.
    renderModal();

    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByLabelText(/reference kind/i)),
    );
  });

  it("returns focus to the opener on Escape", async () => {
    // AC10: "Escape returns focus to the opener". Dropping focus to <body>
    // sends the next Tab to the top of the document.
    const opener = render(<button type="button">outer opener</button>);
    const button = opener.getByRole("button", { name: "outer opener" });
    button.focus();
    const { onClose } = renderModal();

    await userEvent.keyboard("{Escape}");

    expect(onClose).toHaveBeenCalled();
    await waitFor(() => expect(document.activeElement).toBe(button));
  });
});

/**
 * lg-work-model-2925 AC6, AC8, AC10 — the tightened ticket-kind reference.
 *
 * A ticket-kind reference is now only evidence when the DONE ticket it names
 * is a prerequisite of the piece, in its subtree, or explicitly related to it
 * (operator question 90bfc959-791b-4338-8d01-3bc11a8f8ff1). Measured
 * read-only on the live database, 86% of the proxy population (2,234 open leaf
 * tickets) have ZERO done ticket in that union — so the operator meets this
 * rule as a refusal far more often than as a successful submit, and the modal
 * has to state it before the submit and give one way out after it.
 *
 * Only the Error state changes. Loading, Empty, In-flight and Keyboard are
 * pinned above and must stay so.
 */
describe("the tightened ticket-kind rule", () => {
  function refuse(detail = "lg-other-1 is not a prerequisite of, in the subtree of, or related to this piece") {
    mockApi.setTicketConceptual = jest.fn().mockRejectedValue(new ApiError(400, detail, detail));
  }

  /** The hint under the reference id field, located structurally.
   *
   * By position rather than by its words: a helper that finds the hint by
   * matching the copy it is about to assert on cannot fail on the assertion —
   * it throws in the query, which reads as a broken test rather than as
   * missing behaviour.
   */
  function ticketHintText(): string {
    const field = screen.getByLabelText(/reference id/i).closest(".modal-field");
    return (field?.querySelector(".modal-hint")?.textContent ?? "").toLowerCase();
  }

  it("names all three admitted relations in the ticket-kind hint", async () => {
    // AC8: the rule is stated BEFORE the submit. Matched on the three nouns,
    // never on the sentence: AC8 forbids pinning the copy verbatim, because a
    // later edit would then be a test failure for no spec reason.
    renderModal();

    const hint = ticketHintText();

    expect(hint).toContain("prerequisite");
    expect(hint).toMatch(/tree|subtree|above or below/);
    expect(hint).toContain("related");
  });

  it("tells the operator where to make the link", async () => {
    // AC8's added clause over the plan: knowing the rule is not knowing what
    // to do about it, and 86% of pieces have no admitted ticket at all.
    renderModal();

    expect(ticketHintText()).toContain("linked tickets");
  });

  it("leaves the artifact-kind hint alone", async () => {
    // AC8: "the artifact-kind hint is unchanged". Kills the one-hint-for-both
    // edit, which would tell an operator picking Artifact to go link a ticket.
    renderModal();
    await userEvent.selectOptions(screen.getByLabelText(/reference kind/i), "artifact");

    expect(ticketHintText()).toContain("artifact on this piece");
    expect(ticketHintText()).not.toContain("prerequisite");
  });

  it("offers a new-tab link to the piece after a refused clear", async () => {
    // AC6: one control, a link named for the piece's external id, opening in a
    // NEW tab so the typed reference id and baseline survive and no second
    // dialog is stacked on the open one.
    refuse();
    renderModal();

    await fill();
    await userEvent.click(submit());
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));

    const link = await screen.findByRole("link", { name: /lg-work-model-2853/i });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noreferrer");
    expect(link.getAttribute("href")).toContain("lg-work-model-2853");
  });

  it("links to the piece, not to the id the operator pasted", async () => {
    // Kills the link built from the rejected reference id. The operator has to
    // add the edge on THIS piece's Linked tickets; opening the stranger they
    // pasted is the one page that cannot help them.
    refuse();
    renderModal();

    await fill({ id: "lg-some-stranger-9999" });
    await userEvent.click(submit());
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));

    const link = await screen.findByRole("link", { name: /lg-work-model-2853/i });
    expect(link.getAttribute("href")).not.toContain("lg-some-stranger-9999");
  });

  it("shows no such link before anything has been refused", async () => {
    // AC10: only the Error state changes. Kills the link rendered
    // unconditionally, which every assertion above would still pass.
    renderModal();

    expect(screen.queryByRole("link", { name: /lg-work-model-2853/i })).toBeNull();
  });

  it("puts the link after the refusal sentence and before Cancel", async () => {
    // AC6/AC10 keyboard: the new control sits in the tab order after the
    // refusal text and before Cancel, so a keyboard operator reads the reason
    // and then reaches the way out — rather than tabbing past it to Cancel.
    refuse();
    renderModal();

    await fill();
    await userEvent.click(submit());
    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));

    const alert = screen.getByRole("alert");
    const link = screen.getByRole("link", { name: /lg-work-model-2853/i });
    const cancel = screen.getByRole("button", { name: "Cancel" });

    // Node.DOCUMENT_POSITION_FOLLOWING === 4
    expect(alert.compareDocumentPosition(link) & 4).toBeTruthy();
    expect(link.compareDocumentPosition(cancel) & 4).toBeTruthy();
  });

  it("still shows the server's own sentence, not a sentence of its own", async () => {
    // AC9 lands on the server; the modal must not paraphrase it. Kills the
    // edit that replaces the refusal text with client-side copy once it
    // recognises this particular failure.
    refuse("lg-other-1 is not a prerequisite of, in the subtree of, or related to this piece");
    renderModal();

    await fill();
    await userEvent.click(submit());

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
    expect(screen.getByRole("alert")).toHaveTextContent(/lg-other-1/);
  });
});
