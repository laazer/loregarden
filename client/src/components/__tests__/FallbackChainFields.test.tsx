import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { api } from "../../api/client";
import type { FallbackChainState, RuntimeOptions } from "../../api/types";
import { findUsabilityProblems } from "../../lib/usabilityCheck";
import chainFixture from "../../test/fixtures/prod-shape/fallback-chain-loregarden.json";
import { FallbackChainFields } from "../FallbackChainFields";

jest.mock("../../api/client");
const mockApi = api as jest.Mocked<typeof api>;

/** The API's own response over the prod-shape scenario: Codex, Cursor, LM Studio,
 *  with Codex out of quota and Cursor not signed in. */
const recorded = chainFixture as unknown as FallbackChainState;

const OPTIONS: RuntimeOptions = {
  cli_adapters: [
    { id: "default", label: "Workspace default" },
    { id: "local", label: "Local stub (dev/tests)" },
    { id: "claude", label: "Claude Code", available: true },
    { id: "cursor", label: "Cursor Agent", available: true },
    { id: "codex", label: "Codex CLI", available: true },
    { id: "lmstudio", label: "LM Studio", available: false },
    { id: "opencode", label: "OpenCode", available: true },
  ],
  claude_models: [
    { id: "", label: "Default (Claude Code profile)" },
    { id: "sonnet", label: "Sonnet — latest alias" },
  ],
  cursor_models: [{ id: "", label: "Default" }],
  codex_models: [
    { id: "", label: "Default (Codex profile)" },
    { id: "gpt-5.6-terra", label: "gpt-5.6-terra" },
  ],
  claude_efforts: [
    { id: "", label: "Default" },
    { id: "high", label: "High" },
  ],
};

function state(overrides: Partial<FallbackChainState> = {}): FallbackChainState {
  return { ...recorded, ...overrides };
}

function renderFields(onSavingChange = jest.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <FallbackChainFields
        workspaceSlug="loregarden"
        options={OPTIONS}
        disabled={false}
        onSavingChange={onSavingChange}
      />
    </QueryClientProvider>,
  );
  return { ...view, onSavingChange };
}

function providerOrder(): string[] {
  return screen
    .getAllByLabelText(/^Provider \d+$/)
    .map((select) => (select as HTMLSelectElement).value);
}

beforeEach(() => jest.clearAllMocks());

describe("FallbackChainFields over the prod-shape chain", () => {
  it("renders the saved order, one badge per row from the three states", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    const { container } = renderFields();

    await screen.findByRole("button", { name: "Save fallback order" });
    expect(providerOrder()).toEqual(["codex", "cursor", "lmstudio"]);
    const badges = within(container.querySelector("ol") as HTMLElement)
      .getAllByText(/^(Installed|Not installed|Sign-in not detected)$/)
      .map((el) => el.textContent);
    expect(badges).toEqual(["Sign-in not detected", "Installed", "Not installed"]);
    expect(findUsabilityProblems(container)).toEqual([]);
  });

  it("names each unavailable provider, why, and until when, with its own clear", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    renderFields();

    const panel = await screen.findByRole("region", { name: "Unavailable now" });
    expect(within(panel).getByText(/Out of quota · until .*2026/)).toBeInTheDocument();
    expect(within(panel).getByText("Not signed in · until someone clears it")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Clear Codex mark" })).toBeEnabled();
    expect(within(panel).getByRole("button", { name: "Clear Cursor mark" })).toBeEnabled();
  });

  it("has no Unavailable-now section when nothing is marked", async () => {
    mockApi.fallbackChain.mockResolvedValue(state({ unavailable: [] }));
    renderFields();

    await screen.findByRole("button", { name: "Save fallback order" });
    expect(screen.queryByRole("region", { name: "Unavailable now" })).not.toBeInTheDocument();
  });

  it("clearing one mark leaves the other rows usable", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    let finish: (value: FallbackChainState) => void = () => {};
    mockApi.clearProviderUnavailable.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    renderFields();

    fireEvent.click(await screen.findByRole("button", { name: "Clear Codex mark" }));

    expect(await screen.findByRole("button", { name: "Clearing…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Clear Cursor mark" })).toBeEnabled();
    expect(screen.getByLabelText("Provider 1")).toBeEnabled();
    expect(mockApi.clearProviderUnavailable).toHaveBeenCalledWith("loregarden", "codex");
    await act(async () => finish(state({ unavailable: recorded.unavailable.slice(1) })));
    expect(screen.queryByRole("button", { name: "Clear Codex mark" })).not.toBeInTheDocument();
  });

  it("says it is checking while the order loads, with no rows and no skeleton", () => {
    mockApi.fallbackChain.mockReturnValue(new Promise(() => {}));
    renderFields();

    expect(screen.getByRole("status")).toHaveTextContent("Checking which providers are available…");
    expect(screen.queryAllByRole("combobox")).toEqual([]);
  });

  it("says what happens with no fallback order, in the hint tone", async () => {
    mockApi.fallbackChain.mockResolvedValue(state({ entries: [], unavailable: [] }));
    renderFields();

    const empty = await screen.findByText(/^No fallback order\./);
    expect(empty).toHaveClass("modal-hint");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add provider" })).toBeEnabled();
  });

  it("disables Add provider once every provider is in the order", async () => {
    const all = ["codex", "cursor", "lmstudio", "claude", "opencode"].map((adapter) => ({
      adapter,
      model: "",
      effort: "",
      installed: adapter !== "lmstudio",
      sign_in_detected: null,
    }));
    mockApi.fallbackChain.mockResolvedValue(state({ entries: all, unavailable: [] }));
    renderFields();

    expect(await screen.findByRole("button", { name: "Add provider" })).toBeDisabled();
    expect(screen.getByText("Every installed provider is already in the order.")).toBeInTheDocument();
    // A provider already listed cannot be picked again in another row.
    const first = screen.getByLabelText("Provider 1") as HTMLSelectElement;
    const cursorOption = within(first).getByRole("option", { name: "Cursor Agent" }) as HTMLOptionElement;
    expect(cursorOption.disabled).toBe(true);
  });

  it("reorders providers with the move buttons, keeping focus on the control", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    mockApi.setFallbackChain.mockResolvedValue(state());
    renderFields();

    const down = await screen.findByRole("button", { name: "Move Codex down" });
    fireEvent.click(down);
    expect(providerOrder()).toEqual(["cursor", "codex", "lmstudio"]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Move Codex down" })).toHaveFocus());

    // At the bottom edge the pressed button disables; focus moves to its sibling.
    fireEvent.click(screen.getByRole("button", { name: "Move Codex down" }));
    expect(providerOrder()).toEqual(["cursor", "lmstudio", "codex"]);
    expect(screen.getByRole("button", { name: "Move Codex down" })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole("button", { name: "Move Codex up" })).toHaveFocus());

    fireEvent.click(screen.getByRole("button", { name: "Save fallback order" }));
    await waitFor(() =>
      expect(mockApi.setFallbackChain).toHaveBeenCalledWith("loregarden", [
        { adapter: "cursor", model: "", effort: "" },
        { adapter: "lmstudio", model: "", effort: "" },
        { adapter: "codex", model: "gpt-5.6-terra", effort: "" },
      ]),
    );
  });

  it("sends focus to the next Remove, then to Add provider when the list empties", async () => {
    mockApi.fallbackChain.mockResolvedValue(state({ entries: recorded.entries.slice(0, 2) }));
    renderFields();

    fireEvent.click(await screen.findByRole("button", { name: "Remove Codex" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Remove Cursor" })).toHaveFocus());

    fireEvent.click(screen.getByRole("button", { name: "Remove Cursor" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Add provider" })).toHaveFocus());
    expect(screen.getByText(/^No fallback order\./)).toBeInTheDocument();
  });

  it("disables every row control while saving, and joins the modal's busy", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    mockApi.setFallbackChain.mockReturnValue(new Promise(() => {}));
    const { onSavingChange } = renderFields();

    fireEvent.click(await screen.findByRole("button", { name: "Move Codex down" }));
    fireEvent.click(screen.getByRole("button", { name: "Save fallback order" }));

    expect(await screen.findByRole("button", { name: "Saving fallback order…" })).toBeDisabled();
    for (const select of screen.getAllByRole("combobox")) expect(select).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add provider" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Remove Codex" })).toBeDisabled();
    expect(onSavingChange).toHaveBeenLastCalledWith(true);
    expect(mockApi.setFallbackChain).toHaveBeenCalledTimes(1);
  });

  it("keeps the draft and says why when a save fails, so the same draft retries", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    mockApi.setFallbackChain.mockRejectedValue(new Error("entries[0].effort: 'max' is not an effort codex takes"));
    renderFields();

    fireEvent.click(await screen.findByRole("button", { name: "Move Codex down" }));
    fireEvent.click(screen.getByRole("button", { name: "Save fallback order" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("is not an effort codex takes");
    expect(providerOrder()).toEqual(["cursor", "codex", "lmstudio"]);
    expect(screen.getByRole("button", { name: "Save fallback order" })).toBeEnabled();
  });

  it("refuses to offer an editor over an order it could not read", async () => {
    mockApi.fallbackChain.mockRejectedValue(new Error("boom"));
    renderFields();

    expect(await screen.findByRole("alert")).toHaveTextContent("The fallback order didn’t load");
    expect(screen.queryByRole("button", { name: "Save fallback order" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it("labels every select with a real label", async () => {
    mockApi.fallbackChain.mockResolvedValue(state());
    const { container } = renderFields();
    await screen.findByRole("button", { name: "Save fallback order" });

    for (const select of Array.from(container.querySelectorAll("select"))) {
      expect(container.querySelector(`label[for="${select.id}"]`)).not.toBeNull();
    }
    expect(screen.getByLabelText("Codex model")).toHaveValue("gpt-5.6-terra");
  });
});
