/**
 * Adversarial cases for the shared confirm dialog.
 *
 * `ConfirmDialog.test.tsx` binds the two new props and the reason field. This
 * file covers what the dialog does under the inputs its callers actually pass
 * it once a *delete* is behind it, where every one of these is irreversible:
 *
 * * `errorText=""` — what a caller hands over when it clears a failure. An
 *   empty alert is a live region announcing nothing.
 * * An error arriving while a reason is typed. A failure that clears the field
 *   makes the operator retype it to find out whether it fails again.
 * * `isSaving` and dismissal. Escape and the backdrop must not take the dialog
 *   away from under a request already sent, and the confirm must not fire
 *   twice.
 *
 * None of these are specific to the reference library: the dialog is now shared
 * by the library delete, the catalog delete and three older callers, so a
 * regression here reaches all five.
 */

import { fireEvent, render, screen, within } from "@testing-library/react";

import { ConfirmDialog } from "../ConfirmDialog";

const BASE = {
  open: true,
  title: "Delete coolify?",
  description: "This destroys 5 passes and 43 findings.",
  confirmLabel: "Delete coolify",
  isSaving: false,
  onClose: jest.fn(),
  onConfirm: jest.fn(),
};

const backdrop = () => {
  const found = document.body.querySelector(".modal-overlay");
  if (!found) throw new Error("the dialog rendered no backdrop");
  return found;
};

beforeEach(() => jest.clearAllMocks());

test("renders no alert for an empty error, which is how a caller clears one", () => {
  render(<ConfirmDialog {...BASE} errorText="" />);
  // An empty `role="alert"` is a live region that announces nothing and leaves
  // a blank gap under the description.
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("keeps a typed reason when the attempt comes back with an error", () => {
  const { rerender } = render(<ConfirmDialog {...BASE} reasonLabel="Why?" />);
  fireEvent.change(screen.getByRole("textbox", { name: "Why?" }), {
    target: { value: "it was a duplicate" },
  });

  rerender(<ConfirmDialog {...BASE} reasonLabel="Why?" errorText="database is locked" />);

  expect(screen.getByRole("textbox", { name: "Why?" })).toHaveValue("it was a duplicate");
  expect(screen.getByRole("alert")).toHaveTextContent("database is locked");
  expect(screen.getByRole("button", { name: "Delete coolify" })).toBeEnabled();
});

test("does not dismiss on Escape or the backdrop while the action is in flight", () => {
  render(<ConfirmDialog {...BASE} isSaving pendingLabel="Deleting coolify…" />);
  const dialog = screen.getByRole("dialog");

  fireEvent.keyDown(dialog, { key: "Escape" });
  fireEvent.click(backdrop());

  expect(BASE.onClose).not.toHaveBeenCalled();
  expect(screen.getByRole("dialog")).toBeInTheDocument();
});

test("keeps both dismiss CONTROLS usable while the action is in flight", () => {
  // The contract holds back only the accidental dismissals — Escape and the
  // backdrop. A button press is not one, and disabling Cancel left an operator
  // with a dialog they could only wait on. Callers whose only failure surface
  // is this dialog must therefore survive being dismissed mid-flight: see
  // `useDismissedInFlightFailure`.
  render(<ConfirmDialog {...BASE} isSaving pendingLabel="Deleting coolify…" />);
  const dialog = screen.getByRole("dialog");

  const cancel = within(dialog).getByRole("button", { name: "Cancel" });
  expect(cancel).toBeEnabled();
  fireEvent.click(cancel);
  expect(BASE.onClose).toHaveBeenCalledTimes(1);

  const close = within(dialog).getByRole("button", { name: /close/i });
  expect(close).toBeEnabled();
  fireEvent.click(close);
  expect(BASE.onClose).toHaveBeenCalledTimes(2);
});

test("dismisses on Escape and on the backdrop while idle", () => {
  const { unmount } = render(<ConfirmDialog {...BASE} />);
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(BASE.onClose).toHaveBeenCalledTimes(1);
  unmount();

  render(<ConfirmDialog {...BASE} />);
  fireEvent.click(backdrop());
  expect(BASE.onClose).toHaveBeenCalledTimes(2);
});

test("fires the action once however many times the confirm is clicked", () => {
  const { rerender } = render(<ConfirmDialog {...BASE} />);
  const confirm = screen.getByRole("button", { name: "Delete coolify" });
  fireEvent.click(confirm);
  expect(BASE.onConfirm).toHaveBeenCalledTimes(1);

  // The caller flips `isSaving` on the first click; from there the control is
  // disabled, which is what stops the second request.
  rerender(<ConfirmDialog {...BASE} isSaving pendingLabel="Deleting coolify…" />);
  const busy = screen.getByRole("button", { name: "Deleting coolify…" });
  expect(busy).toBeDisabled();
  fireEvent.click(busy);
  fireEvent.click(busy);
  expect(BASE.onConfirm).toHaveBeenCalledTimes(1);
});

test("shows the action's own label while idle, never the pending one", () => {
  render(<ConfirmDialog {...BASE} pendingLabel="Deleting coolify…" />);
  expect(screen.getByRole("button", { name: "Delete coolify" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Deleting coolify…" })).not.toBeInTheDocument();
});

test("names itself and describes itself from the title and the description", () => {
  render(<ConfirmDialog {...BASE} errorText="database is locked" />);
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveAccessibleName("Delete coolify?");
  // The failure is inside the dialog, not appended to its name: a name that
  // changes under the operator is re-announced as a different dialog.
  expect(dialog).toHaveAccessibleName(expect.not.stringContaining("locked"));
  expect(within(dialog).getByRole("alert")).toBeInTheDocument();
});
