/**
 * What BaxterChatPage's test files share: the thread store stand-in, the
 * renderers and the per-test reset. Each test file still declares its own
 * `jest.mock("../../api/client")`, because a mock is hoisted per file.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { ApiError, api, type BaxterChatSnapshot } from "../../api/client";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { useUiStore } from "../../state/uiStore";
import { BaxterChatPage } from "../BaxterChatPage";

/** A thread on one workspace with no focus beyond it, no loop and no branch. */
export const NO_WORKBENCH = {
  focus: {
    all_workspaces: false,
    workspaces: [{ id: "ws-1", slug: "loregarden", fixed: true }],
    initiatives: [],
  },
  feature: null,
  chat_branch: null,
};

export const mockedApi = api as jest.Mocked<typeof api>;

/**
 * How many entries the archive listing returns, as the server does.
 *
 * `list_chat_sessions` orders `updated_at desc` with `limit=50`
 * (server/loregarden/services/baxter_chat_service.py:350-361). The fake used to
 * return Map insertion order with no cap, so a position assertion ("the
 * previous conversation is the second entry") was measuring insertion order and
 * would have read the *new* session second.
 */
export const ARCHIVE_PAGE_SIZE = 50;

/** One archived thread, for a test that needs the scope to already hold some. */
export function threadFixture(
  overrides: Partial<BaxterChatSnapshot> & { id: string },
): BaxterChatSnapshot {
  return {
    workspace_id: "w1",
    scope: "workspace",
    initiative_id: null,
    host_workspace_slug: "loregarden",
    mode: "general",
    ...NO_WORKBENCH,
    title: "Archived chat",
    messages: [],
    pending_approvals: [],
    runtime: DEFAULT_RUNTIME,
    run_status: "idle",
    active_turn_id: null,
    created_at: "2026-11-01T09:00:00.000Z",
    updated_at: "2026-11-01T09:00:00.000Z",
    ...overrides,
  } as BaxterChatSnapshot;
}

/**
 * Put a thread in the store the way the server already holds one.
 *
 * Needed for the Home hand-off criteria: an id the page holds but the store
 * does not is cleared by the 404 reset in `useBaxterChatSession`, so a test
 * that only sets `baxterChatSessionId` proves nothing — the send would land in
 * a fresh session either way.
 */
export function seedThread(
  threads: Map<string, BaxterChatSnapshot>,
  overrides: Partial<BaxterChatSnapshot> & { id: string },
): BaxterChatSnapshot {
  const thread = threadFixture(overrides);
  threads.set(thread.id, thread);
  return thread;
}

/**
 * A stand-in for the server's thread store.
 *
 * The reply now lands on a persisted thread rather than in the send's response,
 * so a test that only stubs the POST would prove nothing about what the page
 * displays. This keeps the same rule the server has: the POST records the turn,
 * a read returns it.
 */
export function fakeChatServer(reply = "Model says ship Home polish.") {
  const threads = new Map<string, BaxterChatSnapshot>();
  let nextId = 1;
  // Strictly increasing, because "newest first" has to be decidable: two
  // creates or sends in the same millisecond would tie, and an ordering
  // assertion would then pass or fail on the tie-break the sort happens to use.
  let clock = Date.parse("2026-12-04T10:00:00.000Z");
  const stamp = () => new Date((clock += 60_000)).toISOString();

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
      mode: "general",
      ...NO_WORKBENCH,
      title: title || "New chat",
      messages: [],
      pending_approvals: [],
      runtime: DEFAULT_RUNTIME,
      run_status: "idle",
      active_turn_id: null,
      created_at: stamp(),
      updated_at: stamp(),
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
      // The server touches the row on a send; without this the listing would
      // order by creation and a resumed thread would never move to the top.
      updated_at: stamp(),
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
    [...threads.values()]
      // As `list_chat_sessions` does: newest first, then the cap.
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
      .slice(0, ARCHIVE_PAGE_SIZE)
      .map((thread) => ({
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

export function renderChat() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/chat"]}>
        <Routes>
          <Route path="/chat/:sessionId?" element={<BaxterChatPage />} />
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
export async function renderChatReady() {
  const result = renderChat();
  await waitFor(() =>
    expect(screen.getByPlaceholderText("What should we ship today?")).toBeEnabled(),
  );
  return result;
}

/** The page's own way back to a hidden workbench; the topbar toggle is AppLayoutChrome's. */
export async function showWorkbenchFromComposer() {
  const composer = document.querySelector<HTMLElement>(".lg-chat-composer")!;
  fireEvent.click(within(composer).getByRole("button", { name: "Chat actions" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Show workbench" }));
}

/** The defaults every BaxterChatPage test starts from; call it in `beforeEach`. */
export function resetBaxterChatPage() {
  sessionStorage.clear();
  // The workbench remembers being hidden; one test must not hide it for the next.
  localStorage.clear();
  // Reset, not clear: call history leaks between tests otherwise, so
  // per-workspace assertions would see requests another test made — and a
  // `mockImplementationOnce` that the test under way never consumed (a held
  // create whose hand-off never ran, say) survives `clearAllMocks` and answers
  // the *next* test's first call, which reads as a real failure in the wrong
  // place. Every implementation this harness relies on is re-installed below.
  jest.resetAllMocks();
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
    newChatWorkspaceSlugs: [],
  });
}
