/**
 * The accept-blueprint dialog: say what it changes before anything is written.
 *
 * `lg-cycles-one-2852` AC10. Accepting the blueprint freezes the appetite and
 * snapshots the scope, and both are hard to undo — so the dialog states how many
 * pieces it will snapshot, their summed range against the appetite, and that
 * changing the appetite afterwards needs a replan review.
 *
 * It **allows** acceptance in both awkward cases. Where the range cannot be
 * computed (0 of 3510 live tickets carry an estimate, so that is every
 * acceptance today) recording an honest unknown beats refusing to baseline;
 * where the low bound exceeds the appetite, the appetite constrains the
 * blueprint by being visible, not by being enforced. A dialog that refused
 * either would refuse every acceptance on the live database.
 *
 * This dialog is not the existing `ScheduleProposal` accept path: that one
 * accepts dates and order. Overloading it would freeze the appetite as a side
 * effect of setting dates, which is the invisible state change the appetite
 * exists to prevent.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "../../../../api/client";
import { AcceptBlueprintDialog } from "../AcceptBlueprintDialog";
import { LARGEST_SUBTREE, appetite, preview } from "./appetiteFixtures";

function renderDialog(props: Partial<Parameters<typeof AcceptBlueprintDialog>[0]> = {}) {
  const onDismiss = jest.fn();
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  const view = render(
    <AcceptBlueprintDialog
      open
      appetite={appetite()}
      preview={preview({ piece_count: 4, unestimated_pieces: 0, comparable: true, estimate_low_total: 6, estimate_high_total: 11 })}
      onDismiss={onDismiss}
      onSubmit={onSubmit}
      {...props}
    />,
  );
  return { ...view, onDismiss, onSubmit };
}

describe("the accept-blueprint dialog", () => {
  it("states the piece count and the range before anything is written — AC10", () => {
    renderDialog();

    expect(screen.getByText("Accept this blueprint as the baseline?")).toBeInTheDocument();
    const text = screen.getByRole("dialog").textContent ?? "";
    expect(text).toMatch(/4 pieces/);
    expect(text).toMatch(/6\D+11/);
    // Against the appetite, named: the range alone does not say what it is being
    // compared to, and 20 on its own could be any figure on the panel.
    expect(text).toMatch(/appetite of 20 cycles/);
    expect(text).toMatch(/replan review/);
  });

  it("names the action in the submit label — AC10", () => {
    renderDialog();

    // "Accept and baseline 4 pieces", not "Submit": the count is the thing the
    // operator is agreeing to.
    expect(screen.getByRole("button", { name: "Accept and baseline 4 pieces" })).toBeInTheDocument();
  });

  it("says N of M pieces carry no estimate and still allows acceptance — AC10", async () => {
    const { onSubmit } = renderDialog({
      preview: preview({ piece_count: 12, unestimated_pieces: 5, comparable: false }),
    });

    expect(
      screen.getByText(
        /5 of 12 pieces carry no estimate, so this baseline cannot be compared to the appetite/,
      ),
    ).toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Accept and baseline 12 pieces" });
    expect(submit).toBeEnabled();

    await userEvent.click(submit);
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });

  it("never renders the uncomparable case as a numeric range — AC10", () => {
    renderDialog({
      preview: preview({ piece_count: 12, unestimated_pieces: 12, comparable: false }),
    });

    const text = screen.getByRole("dialog").textContent ?? "";
    expect(text).not.toMatch(/0\s*[–-]\s*0/);
    expect(text).not.toMatch(/inside appetite/i);
  });

  it("shows the over-appetite flag and still allows acceptance — AC10", async () => {
    const { onSubmit } = renderDialog({
      appetite: appetite({ cycles: 5 }),
      preview: preview({
        piece_count: 3,
        unestimated_pieces: 0,
        comparable: true,
        exceeds_appetite: true,
        estimate_low_total: 12,
        estimate_high_total: 18,
      }),
    });

    expect(screen.getByText(/Over appetite/)).toBeInTheDocument();
    const submit = screen.getByRole("button", { name: "Accept and baseline 3 pieces" });
    expect(submit).toBeEnabled();

    await userEvent.click(submit);
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });

  it("disables and reads Accepting… so the baseline is written once — AC10", async () => {
    let release = () => {};
    const onSubmit = jest.fn(
      () => new Promise<void>((resolve) => { release = () => resolve(); }),
    );
    renderDialog({ onSubmit });

    await userEvent.click(screen.getByRole("button", { name: /Accept and baseline/ }));

    const accepting = await screen.findByRole("button", { name: "Accepting…" });
    expect(accepting).toBeDisabled();
    // A second baseline version is a second snapshot, and growth would then be
    // measured against whichever one a reader happened to load.
    await userEvent.click(accepting);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    release();
  });

  it("cannot be dismissed while the baseline is being written — AC10", async () => {
    let release = () => {};
    const onSubmit = jest.fn(
      () => new Promise<void>((resolve) => { release = () => resolve(); }),
    );
    const { onDismiss } = renderDialog({ onSubmit });

    await userEvent.click(screen.getByRole("button", { name: /Accept and baseline/ }));
    await screen.findByRole("button", { name: "Accepting…" });
    await userEvent.keyboard("{Escape}");

    expect(onDismiss).not.toHaveBeenCalled();
    release();
  });

  it("keeps the dialog open and shows the reason on failure — AC10", async () => {
    const onSubmit = jest
      .fn()
      .mockRejectedValue(new ApiError(400, "an initiative with no pieces cannot be baselined"));
    const { onDismiss } = renderDialog({ onSubmit });

    await userEvent.click(screen.getByRole("button", { name: /Accept and baseline/ }));

    expect(await screen.findByText(/no pieces cannot be baselined/)).toBeInTheDocument();
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("Escape dismisses it before anything is written — AC10", async () => {
    const { onDismiss, onSubmit } = renderDialog();

    await userEvent.keyboard("{Escape}");

    expect(onDismiss).toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("stays a statement and lists no pieces at the largest realistic volume — AC10", () => {
    renderDialog({
      preview: preview({ piece_count: LARGEST_SUBTREE, unestimated_pieces: LARGEST_SUBTREE }),
    });

    // Measured: 256 pieces in the largest live initiative's subtree. The dialog
    // states the count; naming them would be a 256-row list in a modal.
    expect(screen.getByRole("button", { name: `Accept and baseline ${LARGEST_SUBTREE} pieces` })).toBeInTheDocument();
    expect(screen.queryAllByRole("listitem").length).toBeLessThanOrEqual(4);
  });

  it("renders nothing readable while closed — AC10", () => {
    renderDialog({ open: false });

    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
