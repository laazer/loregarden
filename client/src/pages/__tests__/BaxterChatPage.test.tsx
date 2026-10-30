import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { ApiError, api, type BaxterChatSnapshot } from "../../api/client";
import {
  HOME_BAXTER_PROMPT_KEY,
  stashHomeBaxterFiles,
  takeHomeBaxterFiles,
} from "../../lib/homeBaxter";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { useUiStore } from "../../state/uiStore";
import { BaxterChatPage } from "../BaxterChatPage";

/** A thread on one workspace with no focus beyond it, no loop and no branch. */
const NO_WORKBENCH = {
  focus: {
    all_workspaces: false,
    workspaces: [{ id: "ws-1", slug: "loregarden", fixed: true }],
    initiatives: [],
  },
  feature: null,
  chat_branch: null,
};

jest.mock("../../api/client", () => {
  const actual = jest.requireActual("../../api/client");
  return {
    ...actual,
    api: {
      ...actual.api,
      approvals: jest.fn(),
      ticket: jest.fn(),
      ticketTree: jest.fn(),
      tickets: jest.fn(),
      workspaces: jest.fn(),
      initiatives: jest.fn(),
      runtimeOptions: jest.fn(),
      baxterChatSessions: jest.fn(),
      baxterChatSession: jest.fn(),
      createBaxterChatSession: jest.fn(),
      renameBaxterChatSession: jest.fn(),
      deleteBaxterChatSession: jest.fn(),
      setBaxterChatRuntime: jest.fn(),
      sendBaxterChatMessage: jest.fn(),
      stopBaxterChatTurn: jest.fn(),
      uploadBaxterChatAttachment: jest.fn(),
      resolveApproval: jest.fn(),
    },
  };
});

const mockedApi = api as jest.Mocked<typeof api>;

const APPROVAL_FIXTURE = {
  id: "a1",
  title: "Merge retro-tokens",
  level: "ask",
  workspace_slug: "loregarden",
  stage_key: "gate",
  stage_name: "Gate",
  impact: "",
  ticket_id: "t1",
  ticket_external_id: "retro-1",
  kind: "workflow_gate",
  status: "pending",
  run_id: "r1",
  tool_name: "",
  tool_input_json: "{}",
  cli_adapter: "claude",
};

/**
 * A stand-in for the server's thread store.
 *
 * The reply now lands on a persisted thread rather than in the send's response,
 * so a test that only stubs the POST would prove nothing about what the page
 * displays. This keeps the same rule the server has: the POST records the turn,
 * a read returns it.
 */
function fakeChatServer(reply = "Model says ship Home polish.") {
  const threads = new Map<string, BaxterChatSnapshot>();
  let nextId = 1;

  const snapshot = (id: string): BaxterChatSnapshot => {
    const found = threads.get(id);
    if (!found) throw new ApiError(404, "Chat session not found");
    return found;
  };

  mockedApi.createBaxterChatSession.mockImplementation(async (_slug, title = "") => {
    const created: BaxterChatSnapshot = {
      id: `s${nextId++}`,
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: title || "New chat",
      messages: [],
      pending_approvals: [],
      runtime: DEFAULT_RUNTIME,
      run_status: "idle",
      active_turn_id: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    };
    threads.set(created.id, created);
    return created;
  });
  mockedApi.baxterChatSession.mockImplementation(async (_slug, id) => snapshot(id));
  mockedApi.setBaxterChatRuntime.mockImplementation(async (_slug, id, runtime) => {
    const thread = snapshot(id);
    threads.set(id, { ...thread, runtime });
    return runtime;
  });
  mockedApi.sendBaxterChatMessage.mockImplementation(async (_slug, id, content) => {
    const thread = snapshot(id);
    const updated: BaxterChatSnapshot = {
      ...thread,
      title: thread.messages.length ? thread.title : content,
      messages: [
        ...thread.messages,
        { id: `m${nextId++}`, role: "user", content, created_at: new Date().toISOString() },
        { id: `m${nextId++}`, role: "assistant", content: reply, created_at: new Date().toISOString() },
      ],
    };
    threads.set(id, updated);
    return updated;
  });
  mockedApi.stopBaxterChatTurn.mockImplementation(async (_slug, id) => {
    const thread = snapshot(id);
    const updated: BaxterChatSnapshot = {
      ...thread,
      run_status: "idle",
      active_turn_id: null,
      messages: [
        ...thread.messages,
        {
          id: `stop-${nextId++}`,
          role: "assistant",
          content: "Baxter stopped this turn at your request.",
          created_at: new Date().toISOString(),
        },
      ],
    };
    threads.set(id, updated);
    return updated;
  });
  mockedApi.deleteBaxterChatSession.mockImplementation(async (_slug, id) => {
    threads.delete(id);
    return { deleted: id };
  });
  mockedApi.baxterChatSessions.mockImplementation(async () =>
    [...threads.values()].map((thread) => ({
      id: thread.id,
      title: thread.title,
      message_count: thread.messages.length,
      preview: thread.messages[thread.messages.length - 1]?.content ?? "",
      created_at: thread.created_at,
      updated_at: thread.updated_at,
    })),
  );
  return threads;
}

function renderChat() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/chat"]}>
        <Routes>
          <Route path="/chat" element={<BaxterChatPage />} />
          <Route path="/console" element={<div>Console</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/**
 * Chat is confined to one workspace, so the composer stays locked until that
 * workspace is known — typing before then is dropped, not queued.
 */
async function renderChatReady() {
  const result = renderChat();
  await waitFor(() =>
    expect(screen.getByPlaceholderText("What should we ship today?")).toBeEnabled(),
  );
  return result;
}

/** The page's own way back to a hidden workbench; the topbar toggle is AppLayoutChrome's. */
async function showWorkbenchFromComposer() {
  const composer = document.querySelector<HTMLElement>(".lg-chat-composer")!;
  fireEvent.click(within(composer).getByRole("button", { name: "Chat actions" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Show workbench" }));
}

describe("BaxterChatPage", () => {
  beforeEach(() => {
    sessionStorage.clear();
    // The workbench remembers being hidden; one test must not hide it for the next.
    localStorage.clear();
    // Call history leaks between tests otherwise, so per-workspace assertions
    // would see requests another test made.
    jest.clearAllMocks();
    mockedApi.approvals.mockResolvedValue([]);
    mockedApi.ticket.mockRejectedValue(new ApiError(404, "Example ticket not found"));
    mockedApi.ticketTree.mockResolvedValue([]);
    mockedApi.tickets.mockResolvedValue([]);
    mockedApi.runtimeOptions.mockResolvedValue({
      cli_adapters: [
        { id: "default", label: "Workspace default" },
        { id: "claude", label: "Claude Code" },
        { id: "cursor", label: "Cursor" },
      ],
      claude_models: [{ id: "", label: "Default (Claude profile)" }],
      cursor_models: [
        { id: "", label: "Default (Cursor profile)" },
        { id: "gpt-5", label: "GPT-5" },
      ],
      codex_models: [{ id: "", label: "Default (Codex profile)" }],
      lmstudio_models: [{ id: "", label: "Auto" }],
      claude_efforts: [],
      cursor_efforts: [],
      lmstudio_efforts: [],
      cursor_effort_models: [],
      effective: {
        cli_adapter: "claude",
        cli_adapter_source: "workspace",
        model: "",
        model_source: "cli-default",
        effort: "",
        effort_source: "cli-default",
        supports_model: true,
        supports_effort: false,
      },
    });
    mockedApi.workspaces.mockResolvedValue([
      { id: "w1", slug: "loregarden", name: "Loregarden", repo_path: "/tmp" } as never,
      { id: "w2", slug: "blobert", name: "Blobert", repo_path: "/tmp/b" } as never,
    ]);
    mockedApi.initiatives.mockResolvedValue([
      {
        id: "i1",
        external_id: "INI-1",
        title: "Cross-repo launch",
        state: "in_progress",
      } as never,
    ]);
    fakeChatServer();
    // Both the slug and the bound thread are persisted, so leaving them set
    // would leak across tests.
    useUiStore.setState({
      baxterHistoryOpen: false,
      baxterWorkbenchOpen: null,
      chatScope: "",
      workspace: "all",
      baxterChatSessionId: "",
    });
  });

  it("shows a welcoming empty shell with the large Ask Baxter composer", async () => {
    renderChat();
    expect(screen.getByRole("heading", { name: /Good (morning|afternoon|evening)/i })).toBeInTheDocument();
    expect(screen.getByLabelText("Ask Baxter")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("What should we ship today?")).toBeInTheDocument();
    expect(screen.getByText("What should I look at first?")).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.approvals).toHaveBeenCalled());
  });

  it("leaves the model picker to the omnibar rather than the composer", async () => {
    // One picker per conversation, and it is the bar's on every screen — the
    // composer carrying a second copy is the same choice offered twice.
    await renderChatReady();

    expect(screen.queryByRole("button", { name: /Model · /i })).not.toBeInTheDocument();
  });

  it("creates a thread on the first send and shows the persisted reply", async () => {
    await renderChatReady();
    const input = screen.getByPlaceholderText("What should we ship today?");
    fireEvent.change(input, { target: { value: "Hello Baxter" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("loregarden");
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "loregarden",
        "s1",
        "Hello Baxter",
        "",
        [],
      );
    });
    await waitFor(() => {
      expect(screen.getByText("Model says ship Home polish.")).toBeInTheDocument();
    });
    // The thread is bound, so a remount resumes it instead of starting over.
    expect(useUiStore.getState().baxterChatSessionId).toBe("s1");
  });

  it("restores the bound thread from the server on mount", async () => {
    const threads = fakeChatServer();
    threads.set("s9", {
      id: "s9",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Yesterday's triage",
      messages: [
        { id: "m1", role: "user", content: "Where did we stop?", created_at: "2026-07-29T09:00:00Z" },
        { id: "m2", role: "assistant", content: "On the retro-tokens gate.", created_at: "2026-07-29T09:00:01Z" },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "idle",
      active_turn_id: null,
      created_at: "2026-07-29T09:00:00Z",
      updated_at: "2026-07-29T09:00:01Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s9" });

    renderChat();

    expect(await screen.findByText("Where did we stop?")).toBeInTheDocument();
    expect(screen.getByText("On the retro-tokens gate.")).toBeInTheDocument();
  });

  it("falls back to a fresh chat when the bound thread is gone", async () => {
    useUiStore.setState({ baxterChatSessionId: "deleted-thread" });
    renderChat();

    await waitFor(() => expect(useUiStore.getState().baxterChatSessionId).toBe(""));
    expect(screen.getByPlaceholderText("What should we ship today?")).toBeInTheDocument();
  });

  it("locks the composer until it knows which workspace answers", async () => {
    let resolveWorkspaces: (value: unknown) => void = () => undefined;
    mockedApi.workspaces.mockImplementation(
      () => new Promise((resolve) => { resolveWorkspaces = resolve; }) as never,
    );

    renderChat();
    const input = screen.getByPlaceholderText("What should we ship today?");
    expect(input).toBeDisabled();

    fireEvent.change(input, { target: { value: "Hello Baxter" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();

    await act(async () => {
      resolveWorkspaces([
        { id: "w1", slug: "loregarden", name: "Loregarden", repo_path: "/tmp" },
      ]);
    });
    await waitFor(() => expect(input).toBeEnabled());
  });

  it("sends to the picked chat workspace, not the Console filter", async () => {
    useUiStore.setState({ chatScope: "blobert", workspace: "loregarden" });
    await renderChatReady();

    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "What is next here?" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "blobert",
        "s1",
        "What is next here?",
        "",
        [],
      );
    });
  });

  it("scopes its ticket queries to one workspace instead of every workspace", async () => {
    useUiStore.setState({ chatScope: "blobert" });
    await renderChatReady();

    await waitFor(() => expect(mockedApi.tickets).toHaveBeenCalled());
    for (const call of mockedApi.tickets.mock.calls) {
      expect(call[0]).toMatchObject({ workspace: "blobert" });
    }
  });

  it("sends a global chat to the global archive and reads every workspace", async () => {
    useUiStore.setState({ chatScope: "@global", workspace: "loregarden" });
    mockedApi.approvals.mockResolvedValue([
      { ...APPROVAL_FIXTURE, id: "a1", workspace_slug: "loregarden" },
      { ...APPROVAL_FIXTURE, id: "a2", workspace_slug: "blobert" },
    ] as never);
    await renderChatReady();

    // Both workspaces' approvals count: a global chat answers about all of them.
    await screen.findByText(/2 approvals waiting/);
    expect(screen.getByText(/Answering across every workspace/)).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.tickets).toHaveBeenCalled());
    for (const call of mockedApi.tickets.mock.calls) {
      expect(call[0]?.workspace).toBeUndefined();
    }

    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Where are we?" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("@global");
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "@global",
        "s1",
        "Where are we?",
        "",
        [],
      );
    });
  });

  it("names the focused initiative and links to its plan", async () => {
    useUiStore.setState({ chatScope: "@initiative:i1" });
    await renderChatReady();

    expect(
      await screen.findByText(/Working on INI-1 · Cross-repo launch/),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open plan" })).toBeInTheDocument();
  });

  it("widens to the global archive when the focused initiative is gone", async () => {
    useUiStore.setState({ chatScope: "@initiative:deleted" });
    await renderChatReady();

    await waitFor(() => expect(useUiStore.getState().chatScope).toBe("@global"));
  });

  it("drops approvals belonging to another workspace", async () => {
    useUiStore.setState({ chatScope: "loregarden" });
    mockedApi.approvals.mockResolvedValue([
      { ...APPROVAL_FIXTURE, id: "a1", title: "Mine", workspace_slug: "loregarden" },
      { ...APPROVAL_FIXTURE, id: "a2", title: "Theirs", workspace_slug: "blobert" },
    ] as never);
    fakeChatServer("One thing waits on you.");

    await renderChatReady();
    // Only the in-workspace approval counts toward the greeting summary.
    await screen.findByText(/1 approval waiting/);
    expect(screen.queryByText("Theirs")).not.toBeInTheDocument();
  });

  it("renders interactive Home-chat approval cards from the session snapshot", async () => {
    const homeQuestion = {
      ...APPROVAL_FIXTURE,
      id: "hq1",
      title: "Which queue history shape?",
      kind: "cli_question" as const,
      stage_key: "home-chat",
      ticket_id: "",
      ticket_external_id: "",
      questions: [
        {
          question: "Which queue history shape?",
          header: "Shape",
          options: [{ label: "Cards" }, { label: "Table" }],
        },
      ],
    };
    const threads = fakeChatServer();
    threads.set("s-ask", {
      id: "s-ask",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Queue history",
      messages: [
        {
          id: "m1",
          role: "user",
          content: "We need queue history",
          created_at: "2026-07-30T09:00:00Z",
        },
      ],
      pending_approvals: [homeQuestion],
      runtime: DEFAULT_RUNTIME,
      run_status: "awaiting_input",
      active_turn_id: "pending-1",
      created_at: "2026-07-30T09:00:00Z",
      updated_at: "2026-07-30T09:00:01Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s-ask" });
    mockedApi.resolveApproval.mockResolvedValue({
      ...homeQuestion,
      status: "approved",
    } as never);

    renderChat();

    expect(await screen.findByLabelText("Agent is asking")).toBeInTheDocument();
    expect(screen.queryByText("Needs attention")).not.toBeInTheDocument();
    expect(screen.getByText("We need queue history")).toBeInTheDocument();
    expect(screen.getAllByText("Which queue history shape?").length).toBeGreaterThan(0);
    expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument();
    // Ask lives inside the message list, after the user turn — not a strip
    // layered above the thread.
    const thread = document.querySelector(".lg-chat-messages");
    const ask = screen.getByLabelText("Agent is asking");
    expect(thread).toContainElement(ask);
    expect(thread?.querySelector(".lg-chat-turn--ask")).toContainElement(ask);
  });

  it("bootstraps a handoff prompt from Home into the thread", async () => {
    sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, "What should I look at first this morning?");
    mockedApi.approvals.mockResolvedValue([APPROVAL_FIXTURE] as never);
    fakeChatServer("Start with the Merge retro-tokens approval.");

    renderChat();

    await waitFor(() => {
      expect(screen.getByText("What should I look at first this morning?")).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByText("Start with the Merge retro-tokens approval.")).toBeInTheDocument();
    });
    expect(sessionStorage.getItem(HOME_BAXTER_PROMPT_KEY)).toBeNull();
  });

  it("carries files attached on Home into the first turn", async () => {
    mockedApi.uploadBaxterChatAttachment.mockImplementation(async (_slug, _id, file) => ({
      id: `att-${file.name}`,
      name: file.name,
      mime: file.type,
      size: file.size,
      kind: "text",
    }));
    const file = new File(["boom"], "trace.log", { type: "text/plain" });
    sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, "What broke here?");
    stashHomeBaxterFiles([file]);
    fakeChatServer("Line 42.");

    renderChat();

    await waitFor(() =>
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "loregarden",
        expect.any(String),
        "What broke here?",
        "",
        ["att-trace.log"],
      ),
    );
    // Taken once: a later visit to the chat page does not resend them.
    expect(takeHomeBaxterFiles()).toEqual([]);
  });

  it("offers the prompts in the open workbench, and under the composer once it is closed", async () => {
    fakeChatServer("Shall I file it?");
    await renderChatReady();
    const hero = screen.getByLabelText("Ask Baxter");
    const workbench = screen.getByRole("complementary", { name: "Workbench" });
    // One place at a time.
    expect(screen.getAllByRole("group", { name: "Suggested prompts" })).toHaveLength(1);
    expect(within(workbench).getByRole("group", { name: "Suggested prompts" })).toBeInTheDocument();
    expect(within(hero).queryByRole("group", { name: "Suggested prompts" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Hide the workbench" }));
    expect(within(hero).getByRole("group", { name: "Suggested prompts" })).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "hi" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await screen.findByText("Shall I file it?");

    const dock = document.querySelector<HTMLElement>(".baxter-chat-dock");
    const rows = screen.getAllByRole("group", { name: "Suggested prompts" });
    expect(rows).toHaveLength(1);
    expect(dock!.contains(rows[0])).toBe(true);
    // The reply ended on a question, so its answers lead.
    const picks = within(rows[0]).getAllByRole("button").map((b) => b.textContent);
    expect(picks.slice(0, 2)).toEqual(["Yes, go ahead", "No, leave it as is"]);
    expect(picks.length).toBeLessThanOrEqual(4);

    await showWorkbenchFromComposer();
    expect(dock!.querySelector("[aria-label='Suggested prompts']")).toBeNull();
    expect(
      within(screen.getByRole("complementary", { name: "Workbench" })).getByRole("button", {
        name: "Yes, go ahead",
      }),
    ).toBeInTheDocument();
  });

  it("renders assistant replies as markdown", async () => {
    fakeChatServer("**Ship Home polish** with `cursor` next.");
    await renderChatReady();
    const input = screen.getByPlaceholderText("What should we ship today?");
    fireEvent.change(input, { target: { value: "What next?" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(screen.getByText("Ship Home polish").tagName).toBe("STRONG");
      expect(screen.getByText("cursor").tagName).toBe("CODE");
    });
  });

  it("shows an animated loading card while waiting on Baxter", async () => {
    const threads = fakeChatServer();
    let resolveReply: (value: BaxterChatSnapshot) => void = () => undefined;
    mockedApi.sendBaxterChatMessage.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveReply = resolve;
        }),
    );
    await renderChatReady();
    const input = screen.getByPlaceholderText("What should we ship today?");
    fireEvent.change(input, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(screen.getByText("Baxter is looking…")).toBeInTheDocument();
      expect(screen.getByText(/workspace model/i)).toBeInTheDocument();
      expect(document.querySelector(".lg-chat-loading-walker")).toBeTruthy();
      expect(document.querySelector(".baxter-avatar--full.baxter-avatar--walking")).toBeTruthy();
    });
    const settled: BaxterChatSnapshot = {
      id: "s1",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Hello",
      messages: [
        { id: "m1", role: "user", content: "Hello", created_at: "2026-07-30T09:00:00Z" },
        { id: "m2", role: "assistant", content: "On it.", created_at: "2026-07-30T09:00:01Z" },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "idle",
      active_turn_id: null,
      created_at: "2026-07-30T09:00:00Z",
      updated_at: "2026-07-30T09:00:01Z",
    };
    // Settle it on the server too — the page re-reads the thread after a send.
    threads.set("s1", settled);
    await act(async () => {
      resolveReply(settled);
    });
    await waitFor(() => expect(screen.getByText("On it.")).toBeInTheDocument());
  });

  it("keeps the composer busy while the server reports a turn in flight", async () => {
    const threads = fakeChatServer();
    threads.set("s7", {
      id: "s7",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "In flight",
      messages: [
        { id: "m1", role: "user", content: "Still working?", created_at: "2026-07-30T09:00:00Z" },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "running",
      active_turn_id: "m2",
      created_at: "2026-07-30T09:00:00Z",
      updated_at: "2026-07-30T09:00:00Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s7" });

    renderChat();

    // Busy is server-derived, so a reload mid-turn still shows the agent working.
    // The composer stays editable on purpose: `/queue` and `/stop` have to be
    // typeable while a turn is in flight (Send morphs to Stop separately).
    expect(await screen.findByText("Baxter is looking…")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("Reply to Baxter…")).toBeEnabled();
    // Send becomes a working Stop control so a bad turn can be exited.
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
  });

  it("stops an in-flight turn from the composer", async () => {
    const threads = fakeChatServer();
    threads.set("s8", {
      id: "s8",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Stop me",
      messages: [
        { id: "m1", role: "user", content: "Go forever", created_at: "2026-07-30T09:00:00Z" },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "running",
      active_turn_id: "m2",
      created_at: "2026-07-30T09:00:00Z",
      updated_at: "2026-07-30T09:00:00Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s8" });

    renderChat();
    expect(await screen.findByRole("button", { name: "Stop" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    await waitFor(() =>
      expect(mockedApi.stopBaxterChatTurn).toHaveBeenCalledWith("loregarden", "s8"),
    );
    await waitFor(() =>
      expect(screen.getByText(/stopped this turn/i)).toBeInTheDocument(),
    );
    expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument();
  });

  it("surfaces API failures in the thread", async () => {
    mockedApi.sendBaxterChatMessage.mockRejectedValue(
      new ApiError(502, "Baxter unavailable: boom"),
    );
    await renderChatReady();
    const input = screen.getByPlaceholderText("What should we ship today?");
    fireEvent.change(input, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => {
      expect(screen.getByText("Baxter unavailable: boom")).toBeInTheDocument();
    });
  });

  it("starts a new chat when the chat reset is requested", async () => {
    await renderChatReady();
    const input = screen.getByPlaceholderText("What should we ship today?");
    fireEvent.change(input, { target: { value: "Hello" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() => expect(screen.getByText("Hello")).toBeInTheDocument());
    await waitFor(() => expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument());

    act(() => useUiStore.getState().requestBaxterChatReset());
    await waitFor(() => {
      expect(screen.getByPlaceholderText("What should we ship today?")).toBeInTheDocument();
    });
    expect(screen.queryByText("Hello")).not.toBeInTheDocument();
    // The thread is not deleted, only unbound — it is still in the archive.
    expect(mockedApi.deleteBaxterChatSession).not.toHaveBeenCalled();
  });

  it("lists saved conversations in the archive and reopens one", async () => {
    await renderChatReady();
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Triage the stuck tickets" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await waitFor(() =>
      expect(screen.getByText("Model says ship Home polish.")).toBeInTheDocument(),
    );

    act(() => useUiStore.getState().requestBaxterChatReset());
    act(() => useUiStore.getState().setBaxterHistoryOpen(true));

    // The row also holds a delete control naming the same thread, so anchor the match.
    // The prompt row offers the same words, so look in the archive.
    const archive = await screen.findByRole("complementary", { name: "Chat history" });
    const entry = await within(archive).findByRole("button", { name: /^Triage the stuck tickets/ });
    fireEvent.click(entry);

    await waitFor(() => {
      expect(screen.getByText("Model says ship Home polish.")).toBeInTheDocument();
    });
    expect(useUiStore.getState().baxterChatSessionId).toBe("s1");
  });

  it("deletes a conversation from the archive", async () => {
    await renderChatReady();
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Delete me" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    fireEvent.click(await screen.findByRole("button", { name: /Delete Delete me/i }));
    // Permanent, so it asks first; nothing is deleted on the first click.
    const confirm = screen.getByRole("group", { name: "Delete Delete me?" });
    expect(mockedApi.deleteBaxterChatSession).not.toHaveBeenCalled();
    fireEvent.click(within(confirm).getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(mockedApi.deleteBaxterChatSession).toHaveBeenCalledWith("loregarden", "s1"),
    );
    await waitFor(() => expect(useUiStore.getState().baxterChatSessionId).toBe(""));
  });

  it("backs out of a delete with Cancel or Escape, then Escape closes the archive", async () => {
    await renderChatReady();
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Keep me" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    fireEvent.click(await screen.findByRole("button", { name: /Delete Keep me/i }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("group", { name: "Delete Keep me?" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Delete Keep me/i }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("group", { name: "Delete Keep me?" })).not.toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "Chat history" })).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(useUiStore.getState().baxterHistoryOpen).toBe(false);
    expect(mockedApi.deleteBaxterChatSession).not.toHaveBeenCalled();
  });

  it("searches saved chats by title and last reply", async () => {
    fakeChatServer("Shipped the Home polish.");
    await renderChatReady();
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Triage the stuck tickets" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await screen.findByText("Shipped the Home polish.");

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    const archive = await screen.findByRole("complementary", { name: "Chat history" });
    const saved = () => within(archive).queryByRole("button", { name: /^Triage the stuck tickets/ });
    await waitFor(() => expect(saved()).toBeInTheDocument());
    const search = within(archive).getByRole("searchbox", { name: "Search chats" });

    fireEvent.change(search, { target: { value: "home polish" } });
    expect(saved()).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "nothing like this" } });
    expect(saved()).not.toBeInTheDocument();
    fireEvent.click(within(archive).getByRole("button", { name: "Clear search" }));
    expect(saved()).toBeInTheDocument();
  });

  it("opens the fallback history and loads the primitive gallery", async () => {
    const { container } = renderChat();

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    expect(await screen.findByRole("complementary", { name: "Chat history" })).toBeInTheDocument();
    expect(screen.getByText("UI Primitive gallery")).toBeInTheDocument();
    expect(screen.getByText("Filterable kanban")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /UI Primitive gallery/i }));

    await waitFor(() => {
      expect(screen.getByText("Show me examples of every chat UI primitive.")).toBeInTheDocument();
    });
    // The gallery's reasoning has no tool calls, so its one line says so.
    expect(screen.getByRole("button", { name: /Thought it through/ })).toBeInTheDocument();
    expect(screen.getAllByText("client · npm test").length).toBeGreaterThan(0);
    // In the thread; the workbench shows the newest card as well.
    const thread = container.querySelector<HTMLElement>(".baxter-chat-thread");
    expect(thread).not.toBeNull();
    expect(within(thread!).getByText("Workspace schedule")).toBeInTheDocument();
    expect(screen.queryByRole("complementary", { name: "Chat history" })).not.toBeInTheDocument();
    // The gallery is a rendering reference, not a conversation — nothing saved.
    expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();
  });

  it("brackets each gallery card with the ask that produced it", async () => {
    const { container } = renderChat();

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    await screen.findByRole("complementary", { name: "Chat history" });
    fireEvent.click(screen.getByRole("button", { name: /UI Primitive gallery/i }));

    await waitFor(() => {
      expect(screen.getByText("What is scheduled today?")).toBeInTheDocument();
    });
    // Every card is a reply to a visible ask, so no card can read as unattributed.
    const asks = container.querySelectorAll(".lg-chat-turn--user");
    const replies = container.querySelectorAll(".lg-chat-turn--assistant");
    expect(asks.length).toBeGreaterThan(1);
    expect(replies.length).toBe(asks.length);
  });

  it("pairs the thread's fade clearance with the dock that draws the ramp", async () => {
    const { container } = renderChat();

    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    await screen.findByRole("complementary", { name: "Chat history" });
    fireEvent.click(screen.getByRole("button", { name: /UI Primitive gallery/i }));

    await waitFor(() => {
      expect(container.querySelector(".baxter-chat-dock")).not.toBeNull();
    });
    // The ramp is drawn above the dock and needs matching clearance inside the
    // scrollport; one without the other either veils the last card or does nothing.
    expect(container.querySelector(".baxter-chat-thread--faded")).not.toBeNull();
    expect(container.querySelector(".baxter-chat-dock--fade")).not.toBeNull();
  });
  it("uploads attached files before the turn and sends their ids with it", async () => {
    mockedApi.uploadBaxterChatAttachment.mockImplementation(async (_slug, _id, file) => ({
      id: `att-${file.name}`,
      name: file.name,
      mime: file.type,
      size: file.size,
      kind: "text",
    }));
    const { container } = await renderChatReady();
    const picker = container.querySelector<HTMLInputElement>('input[type="file"]');
    expect(picker).not.toBeNull();
    const file = new File(["boom at line 42"], "trace.log", { type: "text/plain" });
    fireEvent.change(picker!, { target: { files: [file] } });
    expect(await screen.findByRole("button", { name: "Remove trace.log" })).toBeInTheDocument();

    // Files alone are enough to send.
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() =>
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "loregarden",
        "s1",
        "",
        "",
        ["att-trace.log"],
      ),
    );
    expect(mockedApi.uploadBaxterChatAttachment).toHaveBeenCalledWith("loregarden", "s1", file);
    // Sent: the tray is cleared for the next message.
    expect(screen.queryByRole("button", { name: "Remove trace.log" })).not.toBeInTheDocument();
  });

  it("refuses a file the server would refuse, without sending anything", async () => {
    const { container } = await renderChatReady();
    const picker = container.querySelector<HTMLInputElement>('input[type="file"]');
    const archive = new File(["PK"], "bundle.zip", { type: "application/zip" });
    fireEvent.change(picker!, { target: { files: [archive] } });

    expect(screen.queryByRole("button", { name: "Remove bundle.zip" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Ask Baxter/i })).toBeDisabled();
    expect(mockedApi.uploadBaxterChatAttachment).not.toHaveBeenCalled();
  });

  it("offers the most valuable ticket from the workbench, and sends it in one click", async () => {
    await renderChatReady();
    const workbench = screen.getByRole("complementary", { name: "Workbench" });
    const row = within(workbench).getByRole("group", { name: "Suggested prompts" });

    fireEvent.click(within(row).getByRole("button", { name: "Find the most valuable ticket" }));

    await waitFor(() =>
      expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
        "loregarden",
        "s1",
        "Find the most valuable ticket",
        "",
        [],
      ),
    );
  });

  it("indexes the thread's cards in the workbench, newest first, each a jump to its card", async () => {
    const { container } = renderChat();
    act(() => useUiStore.getState().setBaxterHistoryOpen(true));
    await screen.findByRole("complementary", { name: "Chat history" });
    fireEvent.click(screen.getByRole("button", { name: /UI Primitive gallery/i }));

    const workbench = await screen.findByRole("complementary", { name: "Workbench" });
    await waitFor(() =>
      expect(workbench.querySelectorAll(".chat-side-history-entry").length).toBeGreaterThan(1),
    );
    // An index, not a second rendering of the card.
    expect(workbench.querySelector(".lg-primitive-parts")).toBeNull();
    const entries = workbench.querySelectorAll<HTMLButtonElement>(".chat-side-history-entry");
    const turns = container.querySelectorAll<HTMLElement>(".lg-chat-turn--assistant[data-message-id]");

    // jsdom has no scrollIntoView; stand one in for this assertion only.
    const original = Element.prototype.scrollIntoView;
    const scrolled = jest.fn();
    Element.prototype.scrollIntoView = scrolled;
    try {
      // Newest first: the top entry is the last assistant turn's card.
      fireEvent.click(entries[0]);
      expect(scrolled.mock.instances[0]).toBe(turns[turns.length - 1]);
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it("hides the workbench and brings it back", async () => {
    await renderChatReady();
    fireEvent.click(screen.getByRole("button", { name: "Hide the workbench" }));
    expect(
      screen.queryByRole("complementary", { name: "Workbench" }),
    ).not.toBeInTheDocument();

    await showWorkbenchFromComposer();
    expect(screen.getByRole("complementary", { name: "Workbench" })).toBeInTheDocument();
  });

  it("keeps History and New chat beside the toggle that hides and shows the workbench", async () => {
    await renderChatReady();
    const inWorkbench = within(screen.getByRole("complementary", { name: "Workbench" }));
    const hide = inWorkbench.getByRole("button", { name: "Hide the workbench" });
    expect(hide).toHaveAttribute("aria-expanded", "true");
    expect(inWorkbench.getByRole("button", { name: "History" })).toBeInTheDocument();
    expect(inWorkbench.getByRole("button", { name: "New chat" })).toBeInTheDocument();

    fireEvent.click(hide);
    expect(screen.queryByRole("complementary", { name: "Workbench" })).not.toBeInTheDocument();
    const controls = within(screen.getByRole("group", { name: "Chat panels" }));
    const history = controls.getByRole("button", { name: "History" });
    expect(controls.getByRole("button", { name: "New chat" })).toBeInTheDocument();
    fireEvent.click(history);
    expect(useUiStore.getState().baxterHistoryOpen).toBe(true);
    expect(history).toHaveAttribute("aria-pressed", "true");

    const show = controls.getByRole("button", { name: "Show the workbench" });
    expect(show).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(show);
    expect(screen.getByRole("complementary", { name: "Workbench" })).toBeInTheDocument();
  });

  it("starts a new chat from the New chat control", async () => {
    await renderChatReady();
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Hello" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));
    await waitFor(() => expect(screen.getByText("Hello")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    await waitFor(() => {
      expect(screen.getByPlaceholderText("What should we ship today?")).toBeInTheDocument();
    });
    expect(screen.queryByText("Hello")).not.toBeInTheDocument();
  });

  it("starts a narrow window without the workbench, which covers the thread there", async () => {
    localStorage.setItem("loregarden.chat.workbenchOpen", "1");
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      matches: query === "(max-width: 1100px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })) as unknown as typeof window.matchMedia;
    try {
      await renderChatReady();
      expect(screen.queryByRole("complementary", { name: "Workbench" })).not.toBeInTheDocument();

      await showWorkbenchFromComposer();
      expect(screen.getByRole("complementary", { name: "Workbench" })).toBeInTheDocument();
      fireEvent.keyDown(document, { key: "Escape" });
      expect(screen.queryByRole("complementary", { name: "Workbench" })).not.toBeInTheDocument();

      await showWorkbenchFromComposer();
      fireEvent.click(screen.getByRole("button", { name: "Close the workbench" }));
      expect(screen.queryByRole("complementary", { name: "Workbench" })).not.toBeInTheDocument();

      // A prompt picked there sends, and gets out of the way of its reply.
      await showWorkbenchFromComposer();
      const workbench = screen.getByRole("complementary", { name: "Workbench" });
      fireEvent.click(within(workbench).getByRole("button", { name: "Find the most valuable ticket" }));
      expect(screen.queryByRole("complementary", { name: "Workbench" })).not.toBeInTheDocument();
      await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    } finally {
      window.matchMedia = original;
    }
  });

  it("leaves a docked workbench open on Escape", async () => {
    await renderChatReady();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByRole("complementary", { name: "Workbench" })).toBeInTheDocument();
  });

  it("keeps the chat's actions in the composer", async () => {
    await renderChatReady();
    const composer = screen.getByPlaceholderText("What should we ship today?").closest(
      ".lg-chat-composer",
    ) as HTMLElement;
    fireEvent.click(within(composer).getByRole("button", { name: "Chat actions" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /History/ }));
    expect(useUiStore.getState().baxterHistoryOpen).toBe(true);
  });

  it("shows a trailing wait status instead of thinking", async () => {
    const threads = fakeChatServer();
    threads.set("s-wait", {
      id: "s-wait",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Push",
      messages: [
        {
          id: "m1",
          role: "user",
          content: "push it",
          created_at: "2026-10-27T21:00:00Z",
        },
        {
          id: "m2",
          role: "assistant",
          content: "Pushing in the background.",
          created_at: "2026-10-27T21:00:01Z",
        },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "waiting",
      active_turn_id: null,
      wait: {
        command: "git push origin HEAD",
        log_path: "/tmp/lg-wait/push.log",
        registered_at: "2026-10-27T21:00:00Z",
        deadline: "2026-10-27T23:00:00Z",
      },
      created_at: "2026-10-27T21:00:00Z",
      updated_at: "2026-10-27T21:00:01Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s-wait" });

    renderChat();

    expect(await screen.findByText("Pushing in the background.")).toBeInTheDocument();
    expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument();
    expect(document.querySelector(".lg-chat-loading-walker")).toBeNull();
    expect(document.querySelector(".baxter-avatar--walking")).toBeNull();
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("git push origin HEAD");
    expect(status).toHaveTextContent("/tmp/lg-wait/push.log");
    expect(status).toHaveTextContent(/left/);
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
    expect(screen.getByPlaceholderText("Reply to Baxter…")).toBeEnabled();
    const suggested = screen.queryByRole("group", { name: "Suggested prompts" });
    if (suggested) {
      for (const button of within(suggested).getAllByRole("button")) {
        expect(button).toBeDisabled();
      }
    }
  });

  it("does not cancel a wait on Escape", async () => {
    const threads = fakeChatServer();
    threads.set("s-wait-esc", {
      id: "s-wait-esc",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Push",
      messages: [
        { id: "m1", role: "user", content: "push it", created_at: "2026-10-27T21:00:00Z" },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "waiting",
      active_turn_id: null,
      wait: {
        command: "git push origin HEAD",
        log_path: "/tmp/lg-wait/push.log",
        registered_at: "2026-10-27T21:00:00Z",
        deadline: "2026-10-27T23:00:00Z",
      },
      created_at: "2026-10-27T21:00:00Z",
      updated_at: "2026-10-27T21:00:01Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s-wait-esc" });

    renderChat();
    expect(await screen.findByRole("button", { name: "Stop" })).toBeEnabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(mockedApi.stopBaxterChatTurn).not.toHaveBeenCalled();
  });

  it("labels a wait-end report as Loregarden, not Baxter", async () => {
    const threads = fakeChatServer();
    threads.set("s-stop-msg", {
      id: "s-stop-msg",
      workspace_id: "w1",
      scope: "workspace",
      initiative_id: null,
      host_workspace_slug: "loregarden",
      ...NO_WORKBENCH,
      title: "Stopped",
      messages: [
        { id: "m1", role: "user", content: "push it", created_at: "2026-10-27T21:00:00Z" },
        {
          id: "m2",
          role: "system",
          content:
            "Stopped waiting for git push origin HEAD at your request. The process was not killed — ask again, or watch /tmp/lg-wait/push.log.",
          created_at: "2026-10-27T21:01:00Z",
        },
      ],
      runtime: DEFAULT_RUNTIME,
      run_status: "idle",
      active_turn_id: null,
      created_at: "2026-10-27T21:00:00Z",
      updated_at: "2026-10-27T21:01:00Z",
    });
    useUiStore.setState({ baxterChatSessionId: "s-stop-msg" });

    renderChat();

    expect(await screen.findByText(/Stopped waiting for git push origin HEAD/)).toBeInTheDocument();
    expect(screen.getByText("Loregarden")).toBeInTheDocument();
  });
});
