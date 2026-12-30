/**
 * The composer's workspace picker for a new Baxter chat: what it ticks, what
 * "All workspaces" and "New project…" do, and its loading, empty, error and
 * keyboard states.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";

import { api } from "../../../api/client";
import type { ChatWorkspaceSelection } from "../../../lib/chatWorkspaces";
import { ChatWorkspacePicker } from "../ChatWorkspacePicker";

jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, api: { ...actual.api, workspaces: jest.fn() } };
});

// The real dialog's create path is AddWorkspaceFlow's own tests'; here only
// what the picker does with the workspace it reports.
jest.mock("../../workspaces/AddWorkspaceFlow", () => ({
  AddWorkspaceFlow: ({
    existingSlugs,
    onCreated,
    onClose,
  }: {
    existingSlugs: string[];
    onCreated: (created: { slug: string }) => void;
    onClose: () => void;
  }) => (
    <div role="dialog" aria-label="Add workspace">
      <span>taken: {existingSlugs.join(",")}</span>
      <button type="button" onClick={() => onCreated({ slug: "fresh" })}>
        Create fresh
      </button>
      <button type="button" onClick={onClose}>
        Cancel
      </button>
    </div>
  ),
}));

const mockedWorkspaces = api.workspaces as jest.MockedFunction<typeof api.workspaces>;

const WORKSPACES = [
  { id: "w1", slug: "loregarden", archived_at: null },
  { id: "w2", slug: "blobert", archived_at: null },
  { id: "w3", slug: "old", archived_at: "2026-11-01T00:00:00Z" },
] as never;

/** Controlled the way the pages hold it, with every change recorded. */
function Harness({
  initial,
  onChange,
  disabled = false,
  fallbackLabel = "INI-1",
}: {
  initial: ChatWorkspaceSelection;
  onChange: (slugs: string[]) => void;
  disabled?: boolean;
  fallbackLabel?: string;
}) {
  const [value, setValue] = useState<ChatWorkspaceSelection>(initial);
  return (
    <ChatWorkspacePicker
      value={value}
      fallbackLabel={fallbackLabel}
      disabled={disabled}
      onChange={(slugs) => {
        onChange(slugs);
        setValue(slugs);
      }}
    />
  );
}

function renderPicker(initial: ChatWorkspaceSelection, disabled = false, fallbackLabel?: string) {
  const onChange = jest.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <Harness initial={initial} onChange={onChange} disabled={disabled} fallbackLabel={fallbackLabel} />
    </QueryClientProvider>,
  );
  return onChange;
}

function trigger(): HTMLElement {
  return screen.getByRole("button", { name: /^Workspaces this chat covers/ });
}

async function openPanel() {
  fireEvent.click(trigger());
  return screen.findByRole("dialog", { name: "Workspaces this chat covers" });
}

beforeEach(() => {
  jest.resetAllMocks();
  mockedWorkspaces.mockResolvedValue(WORKSPACES);
});

test("the trigger names the selection in a few words", () => {
  renderPicker(["loregarden"]);
  expect(trigger()).toHaveTextContent("loregarden");
});

test.each([
  [["loregarden", "blobert"], "loregarden + 1"],
  [[], "All workspaces"],
  [null, "INI-1"],
])("a selection of %j reads %s", (selection, label) => {
  renderPicker(selection as ChatWorkspaceSelection);
  expect(trigger()).toHaveTextContent(label);
});

describe("before any scope resolves", () => {
  test("it says the workspaces are loading, not that there is no workspace", async () => {
    let answer: (value: never) => void = () => {};
    mockedWorkspaces.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    renderPicker(null, false, "");
    expect(trigger()).toHaveTextContent("Loading workspaces…");
    await act(async () => answer(WORKSPACES));
    // Listed but not yet resolved into a scope by the page: still loading.
    expect(trigger()).toHaveTextContent("Loading workspaces…");
  });

  test("with no workspaces at all it says there is none", async () => {
    mockedWorkspaces.mockResolvedValue([] as never);
    renderPicker(null, false, "");
    await waitFor(() => expect(trigger()).toHaveTextContent("No workspace"));
  });

  test("a failed workspace list reads as unavailable", async () => {
    mockedWorkspaces.mockRejectedValue(new Error("down"));
    renderPicker(null, false, "");
    await waitFor(() => expect(trigger()).toHaveTextContent("Workspaces unavailable"));
  });
});

test("ticking adds to the selection, unticking the last returns to every workspace", async () => {
  const onChange = renderPicker(["loregarden"]);
  await openPanel();

  fireEvent.click(await screen.findByRole("checkbox", { name: "blobert" }));
  expect(onChange).toHaveBeenLastCalledWith(["loregarden", "blobert"]);
  expect(trigger()).toHaveTextContent("loregarden + 1");

  fireEvent.click(screen.getByRole("checkbox", { name: "loregarden" }));
  expect(onChange).toHaveBeenLastCalledWith(["blobert"]);
  fireEvent.click(screen.getByRole("checkbox", { name: "blobert" }));
  expect(onChange).toHaveBeenLastCalledWith([]);
  expect(screen.getByRole("checkbox", { name: "All workspaces" })).toBeChecked();
});

test("an archived workspace is not offered", async () => {
  renderPicker([]);
  await openPanel();
  await screen.findByRole("checkbox", { name: "loregarden" });
  expect(screen.queryByRole("checkbox", { name: "old" })).not.toBeInTheDocument();
});

test("All workspaces clears the ticks", async () => {
  const onChange = renderPicker(["loregarden", "blobert"]);
  await openPanel();
  fireEvent.click(await screen.findByRole("checkbox", { name: "All workspaces" }));
  expect(onChange).toHaveBeenLastCalledWith([]);
});

test("New project… adds a workspace and ticks it beside the ones already picked", async () => {
  const onChange = renderPicker(["loregarden"]);
  await openPanel();
  await screen.findByRole("checkbox", { name: "loregarden" });

  fireEvent.click(screen.getByRole("button", { name: "New project…" }));
  const dialog = await screen.findByRole("dialog", { name: "Add workspace" });
  // Archived slugs are taken too, so the dialog is told about them.
  expect(dialog).toHaveTextContent("taken: loregarden,blobert,old");
  fireEvent.click(screen.getByRole("button", { name: "Create fresh" }));

  expect(onChange).toHaveBeenLastCalledWith(["loregarden", "fresh"]);
  expect(screen.queryByRole("dialog", { name: "Add workspace" })).not.toBeInTheDocument();
  expect(trigger()).toHaveFocus();
});

test("with no workspaces it says so and still offers New project…", async () => {
  mockedWorkspaces.mockResolvedValue([]);
  renderPicker(null);
  await openPanel();
  expect(await screen.findByText(/No workspaces yet/)).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New project…" })).toBeInTheDocument();
});

test("a failed workspace list is reported in the panel, not as an empty one", async () => {
  mockedWorkspaces.mockRejectedValue(new Error("server down"));
  renderPicker(["loregarden"]);
  await openPanel();
  expect(await screen.findByRole("alert")).toHaveTextContent("Workspaces didn’t load");
  expect(screen.queryByText(/No workspaces yet/)).not.toBeInTheDocument();
});

test("opening focuses the first choice; Escape closes and returns focus to the trigger", async () => {
  renderPicker(["loregarden"]);
  // Loaded before opening, so the first focusable is the first checkbox.
  await waitFor(() => expect(mockedWorkspaces).toHaveBeenCalled());
  await act(async () => {});
  await openPanel();
  await waitFor(() =>
    expect(screen.getByRole("checkbox", { name: "All workspaces" })).toHaveFocus(),
  );

  fireEvent.keyDown(document, { key: "Escape" });
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Workspaces this chat covers" })).not.toBeInTheDocument(),
  );
  expect(trigger()).toHaveFocus();
});

test("a disabled picker cannot be opened while a chat is being created", () => {
  renderPicker(["loregarden"], true);
  expect(trigger()).toBeDisabled();
});
