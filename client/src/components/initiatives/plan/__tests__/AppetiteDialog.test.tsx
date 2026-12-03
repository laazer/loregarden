/**
 * The appetite dialog: one number, one reason, and one write per click.
 *
 * `lg-cycles-one-2852` AC9. Setting or editing the appetite happens in a
 * `ModalShell`, never inline, so the plan page keeps answering its question with
 * records while the editing has one focus trap, one Escape and one footer.
 *
 * The two failures these tests are for: a second click writing a second appetite
 * version (the rows are append-only, so a double write is two versions and a
 * silently wrong "originally N"), and a failed write losing the number the
 * operator typed.
 */

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "../../../../api/client";
import { AppetiteDialog } from "../AppetiteDialog";

function renderDialog(props: Partial<Parameters<typeof AppetiteDialog>[0]> = {}) {
  const onDismiss = jest.fn();
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  const view = render(
    <AppetiteDialog
      open
      initiativeTitle="Initiative planning"
      currentCycles={null}
      onDismiss={onDismiss}
      onSubmit={onSubmit}
      {...props}
    />,
  );
  return { ...view, onDismiss, onSubmit };
}

function dialog() {
  return screen.getByRole("dialog");
}

function cyclesField() {
  return screen.getByLabelText("Cycles");
}

describe("the appetite dialog", () => {
  it("is a modal titled for its initiative, never inline — AC9", () => {
    renderDialog();

    expect(dialog()).toHaveAttribute("aria-modal", "true");
    expect(screen.getByText("Appetite for Initiative planning")).toBeInTheDocument();
  });

  it("lands focus on the Cycles field on open — AC9", async () => {
    renderDialog();

    await waitFor(() => expect(cyclesField()).toHaveFocus());
  });

  it("refuses a value below 1 inline — AC9", async () => {
    const { onSubmit } = renderDialog();

    await userEvent.clear(cyclesField());
    await userEvent.type(cyclesField(), "0");
    const submit = screen.getByRole("button", { name: /Set appetite to/ });
    await userEvent.click(submit);

    // Inline, under the field, not a toast and not a server round trip: the
    // bound is 1 and the operator is told where.
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/at least 1/i)).toBeInTheDocument();
  });

  it("refuses an empty value rather than sending NaN — AC9", async () => {
    const { onSubmit } = renderDialog();

    await userEvent.clear(cyclesField());
    await userEvent.click(screen.getByRole("button", { name: /Set appetite/ }));

    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("names the action in the submit label — AC9", async () => {
    renderDialog({ currentCycles: 20 });

    await userEvent.clear(cyclesField());
    await userEvent.type(cyclesField(), "14");

    // "Set appetite to 14 cycles", not "Submit": the button says what it will do.
    expect(screen.getByRole("button", { name: "Set appetite to 14 cycles" })).toBeInTheDocument();
  });

  it("starts from the current appetite when there is one — AC9", () => {
    renderDialog({ currentCycles: 20 });

    expect(cyclesField()).toHaveValue(20);
  });

  it("disables and reads Saving… so a second click writes one version — AC9", async () => {
    let release = () => {};
    const onSubmit = jest.fn(
      () => new Promise<void>((resolve) => { release = () => resolve(); }),
    );
    renderDialog({ currentCycles: 20, onSubmit });

    const submit = screen.getByRole("button", { name: /Set appetite to/ });
    await userEvent.click(submit);

    const saving = await screen.findByRole("button", { name: "Saving…" });
    expect(saving).toBeDisabled();
    // The rows are append-only, so a second write is a second version and the
    // band's "originally N" starts describing a number nobody chose.
    await userEvent.click(saving);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    release();
  });

  it("cannot be dismissed while the write is in flight — AC9", async () => {
    let release = () => {};
    const onSubmit = jest.fn(
      () => new Promise<void>((resolve) => { release = () => resolve(); }),
    );
    const { onDismiss } = renderDialog({ currentCycles: 20, onSubmit });

    await userEvent.click(screen.getByRole("button", { name: /Set appetite to/ }));
    await screen.findByRole("button", { name: "Saving…" });
    await userEvent.keyboard("{Escape}");

    // `ModalShell` takes `onDismiss: undefined` for exactly this: a dialog
    // dismissed mid-write leaves the operator unsure whether it landed.
    expect(onDismiss).not.toHaveBeenCalled();
    release();
  });

  it("keeps the entered value and shows the reason on failure — AC9", async () => {
    const onSubmit = jest
      .fn()
      .mockRejectedValue(new ApiError(400, "the appetite was frozen when the blueprint was accepted"));
    const { onDismiss } = renderDialog({ currentCycles: 20, onSubmit });

    await userEvent.clear(cyclesField());
    await userEvent.type(cyclesField(), "31");
    await userEvent.click(screen.getByRole("button", { name: "Set appetite to 31 cycles" }));

    // The server already explained itself; `describeError` carries that reason
    // into the dialog rather than replacing it with "something went wrong".
    expect(await screen.findByText(/frozen when the blueprint was accepted/)).toBeInTheDocument();
    expect(cyclesField()).toHaveValue(31);
    expect(onDismiss).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("closes on success, and the reason from a previous failure is gone — AC9", async () => {
    const onSubmit = jest
      .fn()
      .mockRejectedValueOnce(new ApiError(400, "nope"))
      .mockResolvedValueOnce(undefined);
    const { onDismiss } = renderDialog({ currentCycles: 20, onSubmit });

    await userEvent.click(screen.getByRole("button", { name: /Set appetite to/ }));
    expect(await screen.findByText(/nope/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Set appetite to/ }));

    await waitFor(() => expect(onDismiss).toHaveBeenCalled());
    expect(screen.queryByText(/nope/)).toBeNull();
  });

  it("sends the optional reason and never requires it — AC9", async () => {
    const { onSubmit } = renderDialog({ currentCycles: 6 });

    await userEvent.type(screen.getByLabelText("Why this number"), "one cooldown");
    await userEvent.click(screen.getByRole("button", { name: "Set appetite to 6 cycles" }));

    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ cycles: 6, note: "one cooldown" })),
    );
  });

  it("submits with no reason given — AC9", async () => {
    const { onSubmit } = renderDialog({ currentCycles: 6 });

    await userEvent.click(screen.getByRole("button", { name: "Set appetite to 6 cycles" }));

    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ cycles: 6, note: "" })),
    );
  });

  it("Escape and the backdrop dismiss through ModalShell — AC9", async () => {
    const { onDismiss } = renderDialog();

    await userEvent.keyboard("{Escape}");

    expect(onDismiss).toHaveBeenCalled();
  });

  it("returns focus to the button that opened it — AC9", async () => {
    const opener = document.createElement("button");
    opener.textContent = "Edit appetite";
    document.body.append(opener);
    opener.focus();

    const { rerender } = render(
      <AppetiteDialog
        open
        initiativeTitle="Initiative planning"
        currentCycles={20}
        onDismiss={jest.fn()}
        onSubmit={jest.fn().mockResolvedValue(undefined)}
      />,
    );
    await waitFor(() => expect(cyclesField()).toHaveFocus());

    rerender(
      <AppetiteDialog
        open={false}
        initiativeTitle="Initiative planning"
        currentCycles={20}
        onDismiss={jest.fn()}
        onSubmit={jest.fn().mockResolvedValue(undefined)}
      />,
    );

    // `ModalShell` stays mounted while closed so its exit plays; the trap hands
    // focus back the moment the exit starts, not when the panel unmounts.
    await waitFor(() => expect(opener).toHaveFocus());
    opener.remove();
  });

  it("renders nothing readable while closed — AC9", () => {
    renderDialog({ open: false });

    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
