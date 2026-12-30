/** The Skills tab: what the list says, where the cut falls, and changing a skill's text. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { SkillUsage, StudioSkill } from "../../../api/types";
import { StudioPage } from "../../../pages/StudioPage";

jest.mock("../../../api/client", () => ({
  api: {
    studioAgents: jest.fn().mockResolvedValue([]),
    studioWorkflows: jest.fn().mockResolvedValue([]),
    workspaces: jest.fn().mockResolvedValue([]),
    studioAgentRunStats: jest.fn(),
    studioWorkflowUsage: jest.fn(),
    studioSkills: jest.fn(),
    studioSkillUsage: jest.fn(),
    studioSkillPrompt: jest.fn(),
    studioSkillFile: jest.fn(),
    studioSkillVersions: jest.fn(),
    studioSkillVersion: jest.fn(),
    updateStudioSkill: jest.fn(),
    adoptStudioSkillFile: jest.fn(),
    restoreStudioSkillVersion: jest.fn(),
  },
}));
jest.mock("../../TopbarPageSlot", () => ({ PageTopbar: () => null }));
const mockApi = api as jest.Mocked<typeof api>;

function skill(slug: string, extra: Partial<StudioSkill> = {}): StudioSkill {
  return {
    id: slug,
    slug,
    name: slug,
    description: `When to ${slug}`,
    body: `How to ${slug}.`,
    role_file: `skills/${slug}/SKILL.md`,
    role_file_state: "matches",
    prompt_length: 1200,
    prompt_cap: 2500,
    built_in: true,
    version: 2,
    created_at: "2026-12-01T00:00:00",
    updated_at: "2026-12-01T00:00:00",
    ...extra,
  };
}

const LONG = skill("vulcan", { prompt_length: 5239 });
const EDITED = skill("plan", { role_file_state: "edited" });
const STALE = skill("refactor", { role_file_state: "out_of_date" });
const usedAt = (stage: string, workflow = "tdd") => ({ workflow, stage, agent_id: "planner" });
const USAGE: SkillUsage[] = [
  { slug: "plan", runs: 317, last_run_at: "2026-12-29T04:30:07", uses: [usedAt("plan"), usedAt("plan", "lite"), usedAt("implement"), usedAt("review")] },
  { slug: "refactor", runs: 246, last_run_at: "2026-12-30T04:30:07", uses: [usedAt("implement")] },
  { slug: "vulcan", runs: 0, last_run_at: null, uses: [] },
];

function open(path = "/studio/skills") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  window.history.replaceState(null, "", path);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <StudioPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const row = async (name: string) => (await screen.findByRole("link", { name })).closest("tr")!;

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.studioSkills.mockResolvedValue([LONG, EDITED, STALE]);
  mockApi.studioSkillUsage.mockResolvedValue(USAGE);
  mockApi.studioSkillVersions.mockResolvedValue([]);
  mockApi.studioSkillFile.mockResolvedValue({
    role_file: "skills/plan/SKILL.md",
    state: "edited",
    live_text: EDITED.body,
    file_text: "From the file.",
    file_cut: 0,
  });
});

describe("the list", () => {
  it("names every skill with its runs, most run first, and counts the ones cut off", async () => {
    open();
    await screen.findByText("317");
    const names = screen.getAllByRole("rowheader").map((cell) => within(cell).getAllByRole("link")[0].textContent);
    expect(names).toEqual(["plan", "refactor", "vulcan"]);
    expect(screen.getByText("3 skills · 1 cut off")).toBeInTheDocument();
    expect(await row("vulcan")).toHaveTextContent("never");
  });

  it("tags only a skill that differs from its file, and the tag opens the comparison", async () => {
    open();
    const link = within(await row("plan")).getByRole("link", { name: "Edited here: compare plan with its file" });
    expect(link).toHaveAttribute("href", "/studio/skills/plan?tab=instructions&view=compare");
    expect(within(await row("refactor")).getByText("Out of date")).toBeInTheDocument();
    expect(within(await row("vulcan")).getAllByRole("link")).toHaveLength(1);
  });

  it("measures the cut against the server's cap", async () => {
    open();
    expect(await row("vulcan")).toHaveTextContent("2,739 cut off");
    expect(await row("plan")).toHaveTextContent("all of it");
  });

  it("names each stage once and counts the rest", async () => {
    open();
    await screen.findByText("317");
    expect(await row("plan")).toHaveTextContent("plan, implement +1");
    expect(await row("vulcan")).toHaveTextContent("no stage");
  });

  it("keeps the skills when only their use fails, and prints no zero for it", async () => {
    mockApi.studioSkillUsage.mockRejectedValue(new ApiError(500, "boom"));
    open();
    expect(await screen.findByRole("alert")).toHaveTextContent("Runs and stages did not load");
    expect(await row("plan")).not.toHaveTextContent(/\b0\b|never|no stage/);
  });

  it("says loading, failed, empty and no match apart", async () => {
    let fail: (error: Error) => void = () => {};
    mockApi.studioSkills.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    open();
    expect(screen.getByText("Loading skills…")).toBeInTheDocument();
    fail(new ApiError(500, "boom"));
    mockApi.studioSkills.mockResolvedValueOnce([]);
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByText("No skills yet")).toBeInTheDocument();
  });

  it("filters by name and offers every skill back", async () => {
    open();
    fireEvent.change(await screen.findByRole("searchbox", { name: "Filter skills" }), { target: { value: "zz" } });
    fireEvent.click(screen.getByRole("button", { name: "Show every skill" }));
    expect(await row("plan")).toBeInTheDocument();
  });
});

describe("one skill", () => {
  it("says how much is cut and shows where", async () => {
    mockApi.studioSkillPrompt.mockResolvedValue({ kept: "What arrives.", cut: "What does not." });
    open("/studio/skills/vulcan");
    expect(await screen.findByText("2,739 of 5,239 characters cut off")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "See what is cut" }));
    const cutAt = await screen.findByRole("heading", { name: /Cut off here: 2,739 characters/ });
    expect(cutAt.previousElementSibling).toHaveTextContent("What arrives.");
    expect(cutAt.nextElementSibling).toHaveTextContent("What does not.");
    cutAt.scrollIntoView = jest.fn();
    fireEvent.click(screen.getByRole("button", { name: "Go to the cut" }));
    expect(cutAt).toHaveFocus();
  });

  it("offers no cut for a skill that arrives whole", async () => {
    mockApi.studioSkillPrompt.mockResolvedValue({ kept: "All of it.", cut: "" });
    open("/studio/skills/plan?tab=prompt");
    expect(await screen.findByText("All of it.")).toBeInTheDocument();
    expect(screen.queryByText(/Cut off here/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Go to the cut" })).toBeNull();
  });

  it("asks what changed before saving, and keeps the name and description", async () => {
    mockApi.updateStudioSkill.mockResolvedValue(EDITED);
    open("/studio/skills/plan?tab=instructions");
    fireEvent.change(await screen.findByLabelText("Skill text"), { target: { value: "Shorter." } });
    fireEvent.click(screen.getByRole("button", { name: "Save skill" }));
    const dialog = await screen.findByRole("dialog", { name: "Save plan" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Say what changed.");
    expect(mockApi.updateStudioSkill).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText("What changed?"), { target: { value: "Cut the preamble" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockApi.updateStudioSkill).toHaveBeenCalledWith("plan", {
        name: "plan",
        description: "When to plan",
        body: "Shorter.",
        change_note: "Cut the preamble",
      }),
    );
  });

  it.each([
    [94, "94 characters at its end will be cut off before an agent reads it."],
    [1, "1 character at its end will be cut off before an agent reads it."],
    [0, null],
  ])("says before using the file that %i of its characters would be cut", async (file_cut, words) => {
    mockApi.studioSkillFile.mockResolvedValue({
      role_file: "skills/plan/SKILL.md",
      state: "edited",
      live_text: EDITED.body,
      file_text: "From the file.",
      file_cut,
    });
    mockApi.adoptStudioSkillFile.mockResolvedValue(EDITED);
    open("/studio/skills/plan?tab=instructions&view=compare");
    fireEvent.click(await screen.findByRole("button", { name: "Use the file’s version" }));
    const dialog = await screen.findByRole("dialog");
    if (words) expect(within(dialog).getByText(words)).toBeInTheDocument();
    else expect(within(dialog).queryByText(/cut off/)).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Use the file’s version" }));
    await waitFor(() => expect(mockApi.adoptStudioSkillFile).toHaveBeenCalledWith("plan"));
  });

  it("restores an older version with a note", async () => {
    const base = { created_by: "studio-ui", change_note: "Shorter", created_at: "2026-12-01T00:00:00", by_person: true, changed_settings: [] };
    mockApi.studioSkillVersions.mockResolvedValue([
      { ...base, version: 2, change: "prompt" },
      { ...base, version: 1, change: "first" },
    ]);
    mockApi.studioSkillVersion.mockResolvedValue({ ...base, version: 1, change: "first", prompt: "Old.", prompt_before: null });
    mockApi.restoreStudioSkillVersion.mockResolvedValue(EDITED);
    open("/studio/skills/plan");
    fireEvent.click(within(await screen.findByRole("group", { name: "Versions, oldest first" })).getByRole("button", { name: /v1/ }));
    expect(await screen.findByLabelText("Skill text for v1")).toHaveTextContent("Old.");
    fireEvent.click(screen.getByRole("button", { name: "Restore v1" }));
    const dialog = await screen.findByRole("dialog", { name: "Restore v1?" });
    expect(dialog).toHaveTextContent("Its text, name and description go back to v1");
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore v1" }));
    await waitFor(() =>
      expect(mockApi.restoreStudioSkillVersion).toHaveBeenCalledWith("plan", 1, "Restored from v1"),
    );
  });
});
