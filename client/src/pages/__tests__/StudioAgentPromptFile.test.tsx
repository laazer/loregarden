/** Agent Studio when a prompt differs from its file: the tag, the comparison, and saving a change. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api, type StudioAgent } from "../../api/client";
import { RouterBridgeSync } from "../../components/RouterBridgeSync";
import { TopbarPageSlotProvider } from "../../components/TopbarPageSlot";
import { StudioPage } from "../StudioPage";

jest.mock("../../api/client");
const mockApi = api as jest.Mocked<typeof api>;

const FILE_TEXT = "You write plans.\nQuote each criterion.";

function agent(slug: string, extra: Partial<StudioAgent> = {}): StudioAgent {
  return {
    id: slug,
    slug,
    name: slug,
    description: "Plans.",
    role_body: FILE_TEXT,
    role_file: `agents/${slug}.md`,
    role_file_state: "matches",
    default_model: "",
    timeout: 600,
    default_skill: "",
    mcp_enabled: true,
    mcp_tools: [],
    gate_checks: [],
    handoff_checks: [],
    tool_grants: { posture: "inherit", allowed_tools: [], disallowed_tools: [], mcp_servers: [] },
    tool_grant_warnings: [],
    built_in: true,
    read_only: false,
    version: 3,
    created_at: "2026-09-01T00:00:00",
    updated_at: "2026-09-02T00:00:00",
    ...extra,
  };
}

const MATCHING = agent("matching");
const EDITED = agent("edited", { role_body: "You write short plans.", role_file_state: "edited" });
const STALE = agent("stale", { role_body: "You plan.", role_file_state: "out_of_date" });
const CUSTOM = agent("custom", { built_in: false, role_file: "", role_file_state: "no_file" });
const AGENTS = [MATCHING, EDITED, STALE, CUSTOM];

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.studioAgents.mockResolvedValue(AGENTS);
  mockApi.studioWorkflows.mockResolvedValue([]);
  mockApi.studioMcpToolGuides.mockResolvedValue([]);
  mockApi.studioDefaults.mockResolvedValue({ mcp_tools: [], gate_checks: [], handoff_checks: [] });
  mockApi.mcpServers.mockResolvedValue([]);
  mockApi.skills.mockResolvedValue([]);
  mockApi.workspaces.mockResolvedValue([]);
  mockApi.runtimeOptions.mockResolvedValue({ cli_adapters: [], claude_models: [], cursor_models: [] });
  mockApi.studioAgentRunRecord.mockResolvedValue({ agent_id: "x", stages: [], recent: [] });
  mockApi.studioAgentRunStats.mockResolvedValue([]);
  mockApi.studioAgentVersions.mockResolvedValue([]);
  mockApi.updateStudioAgent.mockResolvedValue(EDITED);
  mockApi.adoptStudioAgentRoleFile.mockResolvedValue(MATCHING);
  mockApi.studioAgentRoleFile.mockImplementation(async (slug) => {
    const found = AGENTS.find((item) => item.slug === slug)!;
    return { role_file: found.role_file!, state: found.role_file_state!, live_text: found.role_body, file_text: FILE_TEXT };
  });
});

function renderStudio(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <RouterBridgeSync />
        <TopbarPageSlotProvider>
          <StudioPage />
        </TopbarPageSlotProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function editRole(slug: string, text: string) {
  renderStudio(`/studio/agents/${slug}?tab=instructions`);
  fireEvent.change(await screen.findByLabelText("Role instructions"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Save agent" }));
}

const saveDialog = (slug: string) => screen.findByRole("dialog", { name: `Save ${slug}` });
const giveReason = (dialog: HTMLElement, reason: string) =>
  fireEvent.change(within(dialog).getByLabelText("What changed?"), { target: { value: reason } });
const pressSave = (dialog: HTMLElement) => fireEvent.click(within(dialog).getByRole("button", { name: /^(Save|Try again)$/ }));

describe("the tag", () => {
  it("is on the agents whose prompt differs from its file, and on no other", async () => {
    renderStudio("/studio/agents");
    const tags = await screen.findAllByRole("link", { name: /with its file$/ });
    expect(tags.map((tag) => tag.getAttribute("aria-label")).sort()).toEqual([
      "Edited here: compare edited with its file",
      "Out of date: compare stale with its file",
    ]);
  });

  it("opens the live prompt beside its file", async () => {
    renderStudio("/studio/agents");
    fireEvent.click(await screen.findByRole("link", { name: "Edited here: compare edited with its file" }));
    const diff = await screen.findByRole("group", { name: "Live prompt and its file" });
    expect(within(diff).getByText("agents/edited.md")).toBeInTheDocument();
    expect(diff.querySelector("del")).toHaveTextContent("You write short plans.");
    expect(within(diff).getByText("Quote each criterion.")).toBeInTheDocument();
  });

  it("opens it from the agent's own page too, and Edit goes back to the field", async () => {
    renderStudio("/studio/agents/stale");
    fireEvent.click(await screen.findByRole("button", { name: "Out of date: compare with its file" }));
    await screen.findByRole("group", { name: "Live prompt and its file" });
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByLabelText("Role instructions")).toHaveValue("You plan.");
  });

  it("offers no comparison for a prompt that matches, even at its address", async () => {
    renderStudio("/studio/agents/matching?tab=instructions&view=compare");
    expect(await screen.findByLabelText("Role instructions")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Compare with file" })).toBeNull();
  });

  it("says the file did not load, and retries", async () => {
    mockApi.studioAgentRoleFile.mockRejectedValueOnce(new Error("boom"));
    renderStudio("/studio/agents/edited?tab=instructions&view=compare");
    expect(await screen.findByText("Its file didn’t load")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("group", { name: "Live prompt and its file" })).toBeInTheDocument();
  });
});

describe("using the file's version", () => {
  it("says what it does, replaces the prompt, and the tag goes", async () => {
    renderStudio("/studio/agents/edited?tab=instructions&view=compare");
    fireEvent.click(await screen.findByRole("button", { name: "Use the file’s version" }));
    const dialog = await screen.findByRole("dialog", { name: "Use the file’s version?" });
    expect(dialog).toHaveTextContent("The next run uses the file’s text.");
    expect(dialog).toHaveTextContent("Updates from its file resume.");
    expect(mockApi.adoptStudioAgentRoleFile).not.toHaveBeenCalled();

    mockApi.studioAgents.mockResolvedValue([
      agent("edited", { version: 4, updated_at: "2026-12-30T00:00:00" }),
    ]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Use the file’s version" }));

    await waitFor(() => expect(mockApi.adoptStudioAgentRoleFile).toHaveBeenCalledWith("edited"));
    await waitFor(() => expect(screen.queryByRole("button", { name: /compare with its file/ })).toBeNull());
    expect(await screen.findByLabelText("Role instructions")).toHaveValue(FILE_TEXT);

    // The comparison is over: a later edit must not bring it back over the field.
    mockApi.studioAgents.mockResolvedValue([agent("edited", { ...EDITED, version: 5, updated_at: "2026-12-31T00:00:00" })]);
    fireEvent.change(screen.getByLabelText("Role instructions"), { target: { value: EDITED.role_body } });
    fireEvent.click(screen.getByRole("button", { name: "Save agent" }));
    const save = await saveDialog("edited");
    giveReason(save, "Shorter again");
    pressSave(save);
    expect(await screen.findByRole("button", { name: "Edited here: compare with its file" })).toBeInTheDocument();
    expect(screen.getByLabelText("Role instructions")).toHaveValue(EDITED.role_body);
  });
});

describe("saving a changed prompt", () => {
  it("asks what changed, refuses an empty answer, and keeps focus on the field", async () => {
    await editRole("matching", "You write short plans.");
    const dialog = await saveDialog("matching");
    giveReason(dialog, "   ");
    pressSave(dialog);
    const field = within(dialog).getByLabelText("What changed?");
    expect(field).toHaveFocus();
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Say what changed.");
    expect(mockApi.updateStudioAgent).not.toHaveBeenCalled();

    giveReason(dialog, " Shorter plans ");
    pressSave(dialog);
    await waitFor(() => expect(mockApi.updateStudioAgent).toHaveBeenCalledTimes(1));
    expect(mockApi.updateStudioAgent.mock.calls[0]).toEqual([
      "matching",
      expect.objectContaining({ role_body: "You write short plans.", change_note: "Shorter plans" }),
    ]);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // Still on the tab it was saved from.
    expect(screen.getByRole("tab", { name: "Instructions" })).toHaveAttribute("aria-selected", "true");
  });

  it("does not ask when only a setting changed", async () => {
    renderStudio("/studio/agents/matching?tab=instructions");
    fireEvent.change(await screen.findByLabelText("Description"), { target: { value: "Other." } });
    fireEvent.click(screen.getByRole("button", { name: "Save agent" }));
    await waitFor(() => expect(mockApi.updateStudioAgent).toHaveBeenCalled());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mockApi.updateStudioAgent.mock.calls[0][1]).not.toHaveProperty("change_note");
  });

  it.each([
    ["matching", "Something else.", true],
    ["stale", "Something else.", true],
    ["stale", FILE_TEXT, false],
    ["edited", "Something else.", false],
    ["custom", "Something else.", false],
  ])("on %s, saving %j says updates stop: %s", async (slug, text, says) => {
    await editRole(slug, text);
    const dialog = await saveDialog(slug);
    if (slug !== "custom") await waitFor(() => expect(mockApi.studioAgentRoleFile).toHaveBeenCalled());
    if (says) expect(await within(dialog).findByText("Updates from its file will stop.")).toBeInTheDocument();
    else {
      await waitFor(() => expect(within(dialog).getByLabelText("What changed?")).toBeInTheDocument());
      expect(within(dialog).queryByText("Updates from its file will stop.")).toBeNull();
    }
  });

  it("keeps the dialog and the reason when the save fails, and offers another try", async () => {
    mockApi.updateStudioAgent.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await editRole("matching", "You write short plans.");
    const dialog = await saveDialog("matching");
    giveReason(dialog, "Shorter plans");
    pressSave(dialog);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Not saved. The server isn’t answering.");
    expect(within(dialog).getByLabelText("What changed?")).toHaveValue("Shorter plans");
    fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(mockApi.updateStudioAgent).toHaveBeenCalledTimes(2));
  });
});
