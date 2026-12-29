/**
 * R12 / AC12: the witnessed, per-document re-anchor, and the three things it
 * must refuse to offer.
 *
 * Design decisions D7-D10 in artifact e4e79202-e8be-427a-a1aa-2e427a3c8e06;
 * verbatim copy, states and thresholds in surface record
 * 0d4dad61-4147-489f-9924-5231539e3248 (lg-code-knowledge-1189).
 *
 * Props contract this stage fixes, since the criteria specify the SURFACE and
 * not the signature:
 *
 *   <DocumentReanchorModal
 *     open artifactId title freshness
 *     onDismiss={() => void}
 *     onReanchor={({ reason, foreignAttested }) => Promise<void>}
 *   />
 *
 * Recorded as an assumption on the ticket; if implement picks another spelling
 * these tests move with it and the behaviour they pin does not.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { DocumentFreshness } from "../../../api/types";
import { DocumentReanchorModal } from "../DocumentReanchorModal";

function freshness(overrides: Partial<DocumentFreshness> = {}): DocumentFreshness {
  return {
    state: "drifted",
    anchored_at: "2026-12-10T00:00:00Z",
    anchor_count: 7,
    drifts: [{ path: "server/pkg/config.py", drift: "changed" }],
    foreign_citations: [],
    anchorable_citation_count: 7,
    reason: "",
    ...overrides,
  };
}

function renderModal(props: Partial<React.ComponentProps<typeof DocumentReanchorModal>> = {}) {
  const onReanchor = jest.fn().mockResolvedValue(undefined);
  const onDismiss = jest.fn();
  render(
    <DocumentReanchorModal
      open
      artifactId="artifact-1"
      title="Prior art — widget rendering"
      freshness={freshness()}
      onDismiss={onDismiss}
      onReanchor={onReanchor}
      {...props}
    />,
  );
  return { onReanchor, onDismiss };
}

const SUBMIT = /Re-anchor this document/;

describe("DocumentReanchorModal", () => {
  it("names the document it is about to re-anchor", () => {
    renderModal();

    expect(
      screen.getByRole("dialog", { name: /Prior art — widget rendering/ }),
    ).toBeInTheDocument();
  });

  it("lists what drifted, by path and by its own word", () => {
    /** D8. The drift list is the body of the modal; a state with no list sends
     * an operator to look for the moved file themselves. */
    renderModal({
      freshness: freshness({
        drifts: [
          { path: "pkg/widget.py", drift: "missing" },
          { path: "server/pkg/config.py", drift: "changed" },
        ],
      }),
    });

    expect(screen.getByText("pkg/widget.py")).toBeInTheDocument();
    expect(screen.getByText("server/pkg/config.py")).toBeInTheDocument();
    expect(screen.getAllByText(/^(missing|changed)$/)).toHaveLength(2);
  });

  it("puts what is missing above what merely changed", () => {
    /**
     * D8, worst-first. BREAK: a flat list in server order buries the one missing
     * file among the changed ones — the ticket's own headline defect reproduced
     * as a scroll position.
     */
    render(
      <DocumentReanchorModal
        open
        artifactId="a"
        title="Doc"
        freshness={freshness({
          drifts: [
            { path: "server/pkg/config.py", drift: "changed" },
            { path: "pkg/widget.py", drift: "missing" },
          ],
          state: "source_gone",
        })}
        onDismiss={jest.fn()}
        onReanchor={jest.fn()}
      />,
    );

    // `document.body`, not the render container: `ModalShell` portals its panel
    // there by design ("Rendered into document.body, not where it is declared"),
    // so a container-scoped read sees an empty string and every ordering
    // assertion over it is vacuously -1 < -1.
    const text = document.body.textContent ?? "";
    expect(text.indexOf("pkg/widget.py")).toBeLessThan(text.indexOf("server/pkg/config.py"));
  });

  it("refuses a vanished source in words and offers no submit at all", () => {
    /**
     * AC11 and D9. The one accidental virtue of the reference, made deliberate:
     * a deleted dependency cannot be stamped clean. A disabled button with no
     * sentence is the same affordance an operator clicks at until it works
     * (ux_answers tie_breaks[4]), so there is no button.
     */
    renderModal({
      freshness: freshness({
        state: "source_gone",
        drifts: [{ path: "server/loregarden/services/old.py", drift: "missing" }],
      }),
    });

    expect(screen.getByText(/no longer exists: server\/loregarden\/services\/old\.py/)).toBeInTheDocument();
    expect(screen.getByText(/edit the document so it no longer derives from that file/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: SUBMIT })).not.toBeInTheDocument();
  });

  it("says what a document citing no source can and cannot do", () => {
    /**
     * The empty state (ux_answers state_copy "empty"). Nothing to submit.
     *
     * `anchorable_citation_count: 0` is what makes this the empty state, NOT
     * `anchor_count: 0` — see the case below, which carries the identical
     * anchor count and drift list and must offer the remedy.
     */
    renderModal({
      freshness: freshness({
        state: "unanchored",
        anchor_count: 0,
        anchorable_citation_count: 0,
        drifts: [],
        anchored_at: null,
      }),
    });

    expect(
      screen.getByText(/cites no source file, so there is nothing to anchor it to/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: SUBMIT })).not.toBeInTheDocument();
  });

  it("offers the re-anchor to a never-anchored document that cites tracked sources", () => {
    /**
     * A1. The day-one state of 1,452 of 1,930 documents: never anchored, so
     * `anchor_count` is 0 and `drifts` is empty — byte-identical to the case
     * above on every field the modal used to read. Keying the empty state on
     * the anchor count withheld the only remedy this ticket ships from the
     * entire corpus it was built for.
     */
    renderModal({
      freshness: freshness({
        state: "unanchored",
        anchor_count: 0,
        anchorable_citation_count: 2,
        drifts: [],
        anchored_at: null,
      }),
    });

    expect(
      screen.queryByText(/cites no source file, so there is nothing to anchor it to/),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/will anchor 2 cited source file\(s\) it names/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: SUBMIT })).toBeInTheDocument();
  });

  it("names the command for the foreign attestation instead of offering a checkbox", async () => {
    /**
     * AC6, after the round-3 security finding, and the reason D10's checkbox is
     * gone. Measured: 5,616 of 6,635 citations name files in outside
     * repositories, and no check can tell one from a path this repository
     * deleted — only a person who knows where the prose came from can. This
     * panel reaches the server over loopback HTTP, where nothing distinguishes
     * an operator's browser from an orchestrated agent POSTing the same route,
     * so `api/tickets.py::DocumentReanchorRequest` withdraws `foreign_attested`
     * and a checkbox here would be an attestation nothing stands behind.
     *
     * What the panel owes the operator instead: the paths, the command, and an
     * honest sentence about what re-anchoring from here will and will not do.
     */
    const { onReanchor } = renderModal({
      freshness: freshness({
        foreign_citations: ["graphify/hooks.py", "graphify/store.py"],
        anchorable_citation_count: 3,
      }),
    });

    const body = document.body;
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(body.textContent).toContain("graphify/hooks.py");
    expect(body.textContent).toContain(
      "loregarden_reanchor_document artifact_id=artifact-1 foreign_attested=true",
    );
    // Honest about the outcome: the local anchors are re-derived and the
    // document still reads Not anchored, which is what the server will do.
    expect(body.textContent).toContain("re-derives the 3 local anchor(s)");

    // And the re-anchor is still offered, because it still does real work.
    await userEvent.click(screen.getByRole("button", { name: SUBMIT }));
    await waitFor(() => expect(onReanchor).toHaveBeenCalled());
    expect(onReanchor).toHaveBeenCalledWith({ reason: "" });
  });

  it("withholds the attestation command where the re-anchor itself is refused", () => {
    /**
     * Measured against the real server: a document whose citations are ALL
     * foreign has no local anchor to write, and
     * `loregarden_reanchor_document … foreign_attested=true` on it comes back
     * "This document cites no source file in this repository, so there is
     * nothing to anchor it to… it is the write that cannot be empty." Printing
     * the command there sends the operator to a refusal. The same holds for a
     * vanished source, which is refused for its own reason.
     */
    renderModal({
      freshness: freshness({
        state: "unanchored",
        anchor_count: 0,
        anchorable_citation_count: 0,
        drifts: [],
        anchored_at: null,
        foreign_citations: ["graphify/hooks.py", "graphify/store.py"],
      }),
    });

    expect(document.body.textContent).not.toContain("loregarden_reanchor_document");
    expect(screen.queryByRole("button", { name: SUBMIT })).not.toBeInTheDocument();
    // It still says what it is, rather than showing an empty panel.
    expect(
      screen.getByText(/cites no source file, so there is nothing to anchor it to/),
    ).toBeInTheDocument();
  });

  it("sends the witness reason the operator typed", async () => {
    /** AC8: the reason is stored with who and when. A field whose value never
     * reaches the call is a witness in name only. */
    const { onReanchor } = renderModal();

    await userEvent.type(screen.getByRole("textbox"), "formatting-only");
    await userEvent.click(screen.getByRole("button", { name: SUBMIT }));

    await waitFor(() =>
      expect(onReanchor).toHaveBeenCalledWith(
        expect.objectContaining({ reason: "formatting-only" }),
      ),
    );
  });

  it("cannot be dismissed mid-save, and guards the submit in its own handler", async () => {
    /**
     * AC12's in-flight criterion, and two traps the ui-design stage named:
     * ModalShell's documented way to say "not dismissible mid-save" is
     * `onDismiss={undefined}`, not a disabled prop; and an `aria-disabled` real
     * button STILL FIRES its click, so the handler must refuse the second one
     * itself — as `ReaderHost.tsx:110` already does for Copy.
     *
     * BREAK: an `aria-disabled` attribute alone passes any test that only reads
     * the attribute, and writes the anchor set twice on a double click.
     */
    let release: () => void = () => {};
    const onReanchor = jest.fn(
      () => new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    const onDismiss = jest.fn();
    renderModal({ onReanchor, onDismiss });

    const submit = screen.getByRole("button", { name: SUBMIT });
    await userEvent.click(submit);

    expect(screen.getByRole("button", { name: /Re-anchoring/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );

    await userEvent.keyboard("{Escape}");
    expect(onDismiss).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: /Re-anchoring/ }));
    expect(onReanchor).toHaveBeenCalledTimes(1);

    release();
    await waitFor(() => expect(onReanchor).toHaveBeenCalledTimes(1));
  });

  it("reports a failure inline, keeps the draft, and offers the retry", async () => {
    /**
     * The error state (ux_answers error_state): `draft_survives` and
     * `retry_offered` are both true, and the message lands under the submit row
     * rather than as a toast behind the overlay — the `reader-fill--error`
     * precedent.
     */
    const onReanchor = jest.fn().mockRejectedValue(new Error("the server refused the write"));
    renderModal({ onReanchor });

    await userEvent.type(screen.getByRole("textbox"), "formatting-only");
    await userEvent.click(screen.getByRole("button", { name: SUBMIT }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Could not re-anchor this document\./,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(/the server refused the write/);
    expect(screen.getByRole("textbox")).toHaveValue("formatting-only");
    expect(screen.getByRole("button", { name: /Re-anchor again/ })).toBeInTheDocument();
  });

  it("offers nothing that re-anchors more than this one document", () => {
    /**
     * AC9 and D7, asserted on the surface rather than only in the service. The
     * mass form of the stamp-with-no-witness is defect 3 of the reference, and a
     * multi-select is the most natural thing for a later ticket to add here.
     */
    render(
      <DocumentReanchorModal
        open
        artifactId="a"
        title="Doc"
        freshness={freshness({ drifts: [{ path: "pkg/widget.py", drift: "changed" }] })}
        onDismiss={jest.fn()}
        onReanchor={jest.fn()}
      />,
    );

    // `document.body` for the same reason as above — a container-scoped query
    // finds zero checkboxes on any implementation, which would pass this
    // assertion against a panel carrying a multi-select.
    expect(document.body.querySelectorAll('input[type="checkbox"]')).toHaveLength(0);
    for (const label of [/all/i, /every/i, /bulk/i, /select/i]) {
      expect(screen.queryByRole("button", { name: label })).not.toBeInTheDocument();
    }
  });
});
