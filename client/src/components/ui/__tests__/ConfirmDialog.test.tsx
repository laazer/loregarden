/**
 * The shared confirm dialog, after the move out of `components/memory/`.
 *
 * The move is forced rather than cosmetic: callers outside `components/memory/`
 * import the same dialog, and an import into `components/memory/` from
 * elsewhere is the wrong edge. It gains exactly two optional props —
 * `errorText` (the one state it lacked) and `pendingLabel` ("Saving…" is the
 * wrong verb for a delete) — and nothing else.
 */

import fs from "fs";
import path from "path";

import { fireEvent, render, screen, within } from "@testing-library/react";

import { ConfirmDialog } from "../ConfirmDialog";

const BASE = {
  open: true,
  title: "Delete coolify?",
  description: "This destroys 5 passes.",
  confirmLabel: "Delete coolify",
  isSaving: false,
  onClose: jest.fn(),
  onConfirm: jest.fn(),
};

beforeEach(() => jest.clearAllMocks());

test("renders a failure under the description as an alert, which it could not before", () => {
  render(<ConfirmDialog {...BASE} errorText="database is locked" />);
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByRole("alert")).toHaveTextContent("database is locked");
});

test("renders no alert when there is no error", () => {
  render(<ConfirmDialog {...BASE} errorText={null} />);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("names the in-flight confirm with pendingLabel, falling back to Saving…", () => {
  const { unmount } = render(
    <ConfirmDialog {...BASE} isSaving pendingLabel="Deleting coolify…" />,
  );
  expect(screen.getByRole("button", { name: "Deleting coolify…" })).toBeDisabled();
  unmount();
  render(<ConfirmDialog {...BASE} isSaving />);
  expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
});

test("asks for no reason when reasonLabel is omitted, and confirms with an empty one", () => {
  render(<ConfirmDialog {...BASE} />);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Delete coolify" }));
  expect(BASE.onConfirm).toHaveBeenCalledWith("");
});

test("still requires a non-whitespace reason when one is asked for", () => {
  render(<ConfirmDialog {...BASE} reasonLabel="Why?" />);
  const confirm = screen.getByRole("button", { name: "Delete coolify" });
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "Why?" }), { target: { value: "  " } });
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "Why?" }), { target: { value: " it is wrong " } });
  expect(confirm).toBeEnabled();
  fireEvent.click(confirm);
  expect(BASE.onConfirm).toHaveBeenCalledWith("it is wrong");
});

test("the old path is gone, with no re-export shim left behind", () => {
  const old = path.resolve(__dirname, "../../memory/ReasonConfirmDialog.tsx");
  expect(fs.existsSync(old)).toBe(false);
  const clientSrc = path.resolve(__dirname, "../../..");
  const stale: string[] = [];
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name !== "node_modules") walk(full);
      } else if (/\.tsx?$/.test(entry.name)) {
        if (/ReasonConfirmDialog/.test(fs.readFileSync(full, "utf8"))) stale.push(full);
      }
    }
  };
  walk(clientSrc);
  expect(stale.filter((f) => !f.endsWith(path.basename(__filename)))).toEqual([]);
});
