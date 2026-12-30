/**
 * An agent's versions: what is put first, what a picked one says, and putting one back.
 *
 * lg-milestone-that-2215: the stored role text is a bounded scrolling <pre>, so it has
 * to be a tab stop. Its loading and missing states are lines in its place, never the
 * labelled box over one line (AC8 there).
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";

import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { StudioAgent, StudioAgentVersion } from "../../../api/studioTypes";
import { useToastStore } from "../../../state/toastStore";
import { agentPrompt } from "../promptRecord";
import { PromptVersionHistory } from "../PromptVersionHistory";

jest.mock("../../../api/client", () => ({
  api: {
    studioAgentVersions: jest.fn(),
    studioAgentVersion: jest.fn(),
    studioAgentRoleFile: jest.fn(),
    restoreStudioAgentVersion: jest.fn(),
  },
}));
const mockApi = api as jest.Mocked<typeof api>;

const AGENT = {
  slug: "planner",
  name: "Planner",
  role_body: "You write plans.",
  built_in: true,
  role_file_state: "matches",
  version: 6,
} as StudioAgent;

function version(number: number, extra: Partial<StudioAgentVersion>): StudioAgentVersion {
  return {
    version: number,
    created_by: "migration",
    change_note: "",
    created_at: "2026-11-01T10:00:00",
    by_person: false,
    change: "prompt",
    changed_settings: [],
    added_tools: [],
    ...extra,
  };
}

const TOOLS: Partial<StudioAgentVersion> = { created_by: "reconcile", change: "tools", changed_settings: ["mcp_tools_json"] };

/** Newest first, as the server sends them. */
const VERSIONS = [
  version(6, { ...TOOLS, added_tools: ["loregarden_find_code"] }),
  version(5, { change: "settings", by_person: true, changed_settings: ["timeout"] }),
  version(4, { by_person: true, created_by: "studio-ui", change_note: "Tighten the scope" }),
  version(3, { ...TOOLS, added_tools: ["loregarden_doctor"] }),
  version(2, { change_note: "20261021_plans_name_files: role body refreshed from seed (x)" }),
  version(1, { change: "first" }),
];

const PROMPTS: Record<number, [string | null, string | null]> = {
  1: ["You plan.", null],
  2: ["You write plans.", "You plan."],
  4: ["You write short plans.", "You write plans."],
  5: ["You write short plans.", "You write short plans."],
  6: ["You write short plans.", "You write short plans."],
};

function renderHistory({ agent = AGENT, dirty = false }: { agent?: StudioAgent; dirty?: boolean } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return render(<PromptVersionHistory record={agentPrompt(agent)} dirty={dirty} />, { wrapper });
}

const pick = async (name: RegExp) =>
  fireEvent.click(within(await screen.findByRole("group", { name: "Versions, oldest first" })).getByRole("button", { name }));

async function askToRestore(number: number) {
  fireEvent.click(screen.getByRole("button", { name: `Restore v${number}` }));
  return screen.findByRole("dialog", { name: `Restore v${number}?` });
}

beforeEach(() => {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
  mockApi.studioAgentVersions.mockResolvedValue(VERSIONS);
  mockApi.studioAgentVersion.mockImplementation(async (_slug, number) => ({
    ...VERSIONS.find((row) => row.version === number)!,
    prompt: PROMPTS[number][0],
    prompt_before: PROMPTS[number][1],
  }));
  mockApi.studioAgentRoleFile.mockResolvedValue({
    role_file: "agents/planner.md",
    state: "matches",
    live_text: "You write plans.",
    file_text: "You write plans.",
  });
  mockApi.restoreStudioAgentVersion.mockResolvedValue(AGENT);
});

describe("what the history puts first", () => {
  it("draws prompt and settings versions on the app's vine, and folds tool updates", async () => {
    const { container } = renderHistory();
    const vine = await screen.findByRole("group", { name: "Versions, oldest first" });
    expect(within(vine).getAllByRole("button").map((button) => button.textContent?.match(/v\d+/)?.[0])).toEqual([
      "v1",
      "v2",
      "v4",
      "v5",
    ]);
    const marks = [...container.querySelectorAll(".vine-row-node")].map((node) => node.getAttribute("data-mark"));
    expect(marks).toEqual(["leaf", "leaf", "leaf", "bud-closed"]);
    const fold = screen.getByText("2 automatic tool updates, up to v6, the current version");
    expect(fold.closest("details")).not.toHaveAttribute("open");
    expect(screen.getByText("+ find code")).toBeInTheDocument();
  });

  it("opens on the newest prompt change, with its reason and what changed", async () => {
    renderHistory();
    expect(await screen.findByText("Tighten the scope")).toBeInTheDocument();
    const diff = await screen.findByRole("group", { name: "What v4 changed" });
    expect(diff.querySelector("ins mark")).toHaveTextContent("short");
  });

  it("says which settings a settings version changed", async () => {
    renderHistory();
    await pick(/v5/);
    expect(screen.getByText("Changed timeout")).toBeInTheDocument();
  });

  it("shows a version's whole text in a pane the keyboard can scroll", async () => {
    renderHistory();
    await pick(/v2/);
    fireEvent.click(screen.getByRole("button", { name: "Full text" }));
    const pane = await screen.findByRole("group", { name: "Role text for v2" });
    expect(pane).toHaveTextContent("You write plans.");
    expect(pane).toHaveAttribute("tabindex", "0");
    expect(pane).toHaveClass("scroll-focus-ring");
    // Its controls come before it, so that is where Shift+Tab goes.
    pane.focus();
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Restore v2" })).toHaveFocus();
  });
});

describe("restoring", () => {
  it("asks first, and says updates will stop when the version differs from the file", async () => {
    renderHistory({ dirty: true });
    await pick(/v1/);
    const dialog = await askToRestore(1);
    expect(mockApi.restoreStudioAgentVersion).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("Updates from its file will stop.")).toBeInTheDocument();
    expect(within(dialog).getByText("Your unsaved changes are discarded.")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore v1" }));
    await waitFor(() => expect(mockApi.restoreStudioAgentVersion).toHaveBeenCalledWith("planner", 1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("does not claim updates stop when the version is the file's own text", async () => {
    renderHistory();
    await pick(/v2/);
    const dialog = await askToRestore(2);
    await waitFor(() => expect(mockApi.studioAgentRoleFile).toHaveBeenCalled());
    await screen.findByText(/go back to v2/);
    expect(within(dialog).queryByText(/Updates from its file/)).toBeNull();
    expect(within(dialog).queryByText(/unsaved/)).toBeNull();
  });

  it("shows the server's reason for refusing, and does not offer the same request again", async () => {
    const reason = "v2 was saved without its prompt, so restoring it would erase planner's instructions.";
    mockApi.restoreStudioAgentVersion.mockRejectedValue(new ApiError(409, reason));
    v2LostItsPrompt();
    renderHistory();
    await pick(/v2/);
    expect(await screen.findByText("v2 was saved without its role text.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Role text for v2" })).toBeNull();
    const dialog = await askToRestore(2);
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore v2" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(reason);
    expect(within(dialog).getByRole("button", { name: "Restore v2" })).toBeDisabled();
  });

  it("toasts a failure that arrives after the dialog was closed, and only then", async () => {
    let fail: (error: Error) => void = () => {};
    mockApi.restoreStudioAgentVersion.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)));
    renderHistory();
    await pick(/v2/);
    const dialog = await askToRestore(2);
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore v2" }));
    await waitFor(() => expect(mockApi.restoreStudioAgentVersion).toHaveBeenCalled());
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(useToastStore.getState().toasts).toEqual([]);
    fail(new Error("boom"));
    await waitFor(() => expect(useToastStore.getState().toasts.map((toast) => toast.title)).toEqual(["Restore v2 failed"]));
    // Said once: the next open does not repeat it.
    expect(within(await askToRestore(2)).queryByRole("alert")).toBeNull();
  });

  it("offers another try when the server did not answer", async () => {
    mockApi.restoreStudioAgentVersion.mockRejectedValue(new TypeError("Failed to fetch"));
    renderHistory();
    await pick(/v2/);
    const dialog = await askToRestore(2);
    fireEvent.click(within(dialog).getByRole("button", { name: "Restore v2" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Nothing changed. The server isn’t answering.");
    fireEvent.click(within(dialog).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(mockApi.restoreStudioAgentVersion).toHaveBeenCalledTimes(2));
  });
});

function v2LostItsPrompt() {
  mockApi.studioAgentVersion.mockResolvedValue({ ...VERSIONS[4], prompt: null, prompt_before: "You plan." });
}

describe("a failed read is never told as an empty one", () => {
  it("says the role text did not load, and retries — lg-frontend-quality-2435 AC3", async () => {
    mockApi.studioAgentVersion.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    renderHistory();
    expect(await screen.findByText("Role text for v4 didn’t load")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("group", { name: "What v4 changed" })).toBeInTheDocument();
  });

  it("says the versions did not load, not that there are none", async () => {
    mockApi.studioAgentVersions.mockRejectedValue(new Error("boom"));
    renderHistory();
    expect(await screen.findByText("Versions didn’t load")).toBeInTheDocument();
    expect(screen.queryByText(/No versions yet/)).toBeNull();
  });

  it("says there are none once the read has succeeded with none", async () => {
    mockApi.studioAgentVersions.mockResolvedValue([]);
    renderHistory();
    expect(screen.getByText("Loading versions…")).toBeInTheDocument();
    expect(await screen.findByText(/No versions yet/)).toBeInTheDocument();
  });
});
