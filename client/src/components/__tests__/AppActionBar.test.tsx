import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";

import { AppActionBar } from "../AppActionBar";
import * as apiClient from "../../api/client";
import {
  useActiveChatSession,
  type ChatAgents,
  type ChatModelBinding,
  type ScreenPrompts,
} from "../../hooks/useActiveChatSession";
import { INITIATIVE_PLANNING, INITIATIVE_TRIAGE, TRY_ASKING } from "../../lib/dockChatPrompts";
import { useTerminalTarget } from "../../hooks/useTerminalTarget";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { useUiStore } from "../../state/uiStore";

jest.mock("../../hooks/useActiveChatSession");
jest.mock("../../hooks/useTerminalTarget");
jest.mock("../../api/client", () =>
  jest.requireActual("../../test/apiClientMock"),
);

const mockResolver = useActiveChatSession as jest.MockedFunction<
  typeof useActiveChatSession
>;
const mockTerminal = useTerminalTarget as jest.MockedFunction<
  typeof useTerminalTarget
>;
const mockApi = apiClient.api as unknown as { runtimeOptions: jest.Mock; ticket: jest.Mock };

function renderBar(ui: ReactElement = <AppActionBar />) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

/** The sheet opens when the composer takes focus, as it does for a person. */
function openSheet() {
  const composer = screen.getByRole("textbox");
  act(() => composer.focus());
}

function bind(overrides: Partial<ReturnType<typeof useActiveChatSession>>) {
  return {
    session: null,
    label: "",
    ticketId: "t1",
    pendingApprovals: [],
    branch: null,
    archive: null,
    composedOnScreen: false,
    screenPrompts: null,
    agents: null,
    assistantLabel: "Baxter",
    composerBlocked: null,
    ...overrides,
    // As the real hook does: the openers follow the bound conversation's kind.
    promptKind: overrides.promptKind ?? overrides.session?.kind ?? "",
  } as ReturnType<typeof useActiveChatSession>;
}

function model(overrides: Partial<ChatModelBinding> = {}): ChatModelBinding {
  return {
    assistant: "Baxter",
    scopeLabel: "Baxter",
    workspaceSlug: "loregarden",
    runtime: DEFAULT_RUNTIME,
    setRuntime: jest.fn().mockResolvedValue(undefined),
    isSavingRuntime: false,
    isBusy: false,
    ...overrides,
  };
}

function session(overrides = {}) {
  return {
    kind: "ticket-triage" as const,
    id: "t1",
    messages: [],
    isBusy: false,
    activeTurnId: null,
    canAct: true,
    isLoading: false,
    error: null,
    loadError: false,
    send: jest.fn().mockResolvedValue({}),
    stop: jest.fn().mockResolvedValue({}),
    isStopping: false,
    ...overrides,
  };
}

beforeEach(() => {
  jest.clearAllMocks();
  useUiStore.setState({
    copilotOpen: false,
    copilotHistoryOpen: false,
    terminalOpen: false,
    utilityDockEdge: "bottom",
  });
  mockTerminal.mockReturnValue({
    workspaceSlug: "loregarden",
    agent: "implementer",
  });
  mockApi.ticket.mockResolvedValue({
    id: "t1",
    external_id: "LG-1",
    artifacts: {
      logs: [{ time: "10:00:00", tag: "ERR", text: "pytest exited 1" }],
      live: null,
    },
  });
  mockApi.runtimeOptions.mockResolvedValue({
    cli_adapters: [
      { id: "default", label: "Workspace default" },
      { id: "cursor", label: "Cursor" },
    ],
    claude_models: [{ id: "", label: "Default (Claude profile)" }],
    cursor_models: [{ id: "gpt-5", label: "GPT-5" }],
    codex_models: [],
    lmstudio_models: [],
    claude_efforts: [],
    cursor_efforts: [],
    lmstudio_efforts: [],
    cursor_effort_models: [],
  });
});

it("sends through the bound session, not its own transport", () => {
  const bound = session();
  mockResolver.mockReturnValue(
    bind({ session: bound, label: "Ticket triage" }),
  );

  renderBar();
  const input = screen.getByPlaceholderText("Message about this ticket…");
  fireEvent.change(input, { target: { value: "why did verify reject?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(bound.send).toHaveBeenCalledWith("why did verify reject?", {
    autoApprove: false,
    skill: "",
  });
});

it("opens the thread on send so the reply is not answered behind a collapsed dock", () => {
  mockResolver.mockReturnValue(
    bind({ session: session(), label: "Ticket triage" }),
  );

  renderBar();
  fireEvent.change(screen.getByPlaceholderText("Message about this ticket…"), {
    target: { value: "status?" },
  });
  fireEvent.keyDown(screen.getByPlaceholderText("Message about this ticket…"), {
    key: "Enter",
  });

  expect(useUiStore.getState().copilotOpen).toBe(true);
});

it("carries the auto-approve choice into the turn it was set for", () => {
  const bound = session();
  mockResolver.mockReturnValue(
    bind({ session: bound, label: "Ticket triage" }),
  );

  renderBar();
  openSheet();
  fireEvent.click(screen.getByRole("button", { name: "Auto-approve" }));
  fireEvent.change(screen.getByPlaceholderText("Message about this ticket…"), {
    target: { value: "run the tests" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(bound.send).toHaveBeenCalledWith("run the tests", {
    autoApprove: true,
    skill: "",
  });
});

it("sends a quick opener while collapsed", () => {
  const bound = session();
  mockResolver.mockReturnValue(
    bind({ session: bound, label: "Ticket triage" }),
  );

  renderBar();
  openSheet();
  fireEvent.click(
    screen.getByRole("button", { name: "What is blocking this ticket?" }),
  );

  expect(bound.send).toHaveBeenCalledWith("What is blocking this ticket?", {
    autoApprove: false,
    skill: "",
  });
});

it("offers shipping the work when the conversation sits on its own branch", () => {
  const bound = session();
  mockResolver.mockReturnValue(
    bind({ session: bound, label: "Ticket triage", branch: "feat/thing" }),
  );

  renderBar();
  openSheet();
  fireEvent.click(screen.getByRole("button", { name: "Commit, push, and open a PR" }));

  expect(bound.send).toHaveBeenCalledWith("Commit, push, and open a PR", {
    autoApprove: false,
    skill: "",
  });
});

it("withholds shipping on the default branch — there is nothing to open a PR against", () => {
  mockResolver.mockReturnValue(
    bind({ session: session({ kind: "branch-triage" }), label: "Branch · main", branch: "main" }),
  );

  renderBar();

  expect(
    screen.queryByRole("button", { name: "Commit, push, and open a PR" }),
  ).not.toBeInTheDocument();
});

it("keeps the quick prompts once the thread is open", () => {
  mockResolver.mockReturnValue(
    bind({ session: session(), label: "Ticket triage" }),
  );
  useUiStore.setState({ copilotOpen: true });

  renderBar();
  openSheet();

  expect(
    screen.getByRole("button", { name: "What is blocking this ticket?" }),
  ).toBeInTheDocument();
});

it("answers the reply on screen rather than repeating the openers", () => {
  const bound = session({
    messages: [
      { id: "u1", role: "user", content: "What is blocking this ticket?" },
      { id: "a1", role: "assistant", content: "The gate failed. Should I rerun it?" },
    ],
  });
  mockResolver.mockReturnValue(bind({ session: bound, label: "Ticket triage" }));
  useUiStore.setState({ copilotOpen: true });

  renderBar();
  openSheet();
  fireEvent.click(screen.getByRole("button", { name: "Yes, go ahead" }));

  expect(bound.send).toHaveBeenCalledWith("Yes, go ahead", { autoApprove: false, skill: "" });
  expect(
    screen.queryByRole("button", { name: "What is blocking this ticket?" }),
  ).not.toBeInTheDocument();
});

it("names the bound conversation while collapsed", () => {
  mockResolver.mockReturnValue(
    bind({ session: session(), label: "Ticket triage" }),
  );

  renderBar();

  expect(screen.getByText(/On Ticket triage/)).toBeInTheDocument();
});

it("expands and collapses the thread from Baxter", () => {
  mockResolver.mockReturnValue(
    bind({ session: session(), label: "Ticket triage" }),
  );

  renderBar();
  fireEvent.click(screen.getByRole("button", { name: "Expand Baxter" }));
  expect(useUiStore.getState().copilotOpen).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "Collapse Baxter" }));
  expect(useUiStore.getState().copilotOpen).toBe(false);
});

it("surfaces a decision waiting on the operator", () => {
  // An agent question becomes an approval, never a chat message. A bar that
  // showed only messages would sit on "working…" with nothing to answer.
  mockResolver.mockReturnValue(
    bind({
      session: session(),
      label: "Ticket triage",
      pendingApprovals: [
        { id: "a1", title: "Which shape?", kind: "cli_question" },
      ] as never,
    }),
  );

  renderBar();

  expect(screen.getByText(/1 waiting on you/i)).toBeInTheDocument();
});

it("prefers the waiting decision over the busy indicator", () => {
  // Both are true while an agent waits on an answer; only one is actionable.
  mockResolver.mockReturnValue(
    bind({
      session: session({ isBusy: true }),
      label: "Ticket triage",
      pendingApprovals: [
        { id: "a1", title: "Which shape?", kind: "cli_question" },
      ] as never,
    }),
  );

  renderBar();

  expect(screen.getByText(/waiting on you/i)).toBeInTheDocument();
  expect(screen.queryByText(/working…/)).not.toBeInTheDocument();
});

it("turns Send into Stop while a Baxter turn is in flight", () => {
  const stop = jest.fn().mockResolvedValue({});
  mockResolver.mockReturnValue(
    bind({
      session: session({
        kind: "baxter-home",
        isBusy: true,
        stop,
        isStopping: false,
      }),
      label: "Baxter · loregarden",
      ticketId: null,
      archive: {
        scope: "loregarden",
        sessionId: "s1",
        openSession: jest.fn(),
        startNewChat: jest.fn(),
        sendInNewChat: jest.fn().mockResolvedValue(undefined),
        forkSession: jest.fn().mockResolvedValue(undefined),
        forkFromMessage: jest.fn().mockResolvedValue(undefined),
      },
    }),
  );

  renderBar();

  const stopBtn = screen.getByRole("button", { name: "Stop" });
  expect(stopBtn).toBeEnabled();
  fireEvent.click(stopBtn);
  expect(stop).toHaveBeenCalled();
});

const CHAT_WAIT = {
  command: "git push origin HEAD",
  log_path: "/tmp/lg-wait/push.log",
  registered_at: "2026-10-27T21:00:00Z",
  deadline: "2026-10-27T23:00:00Z",
};

function waitingSession(overrides = {}) {
  return session({
    isBusy: true,
    activeTurnId: null,
    runStatus: "waiting",
    wait: CHAT_WAIT,
    ...overrides,
  });
}

it("keeps Stop on a ticket-triage wait", () => {
  const stop = jest.fn().mockResolvedValue({});
  mockApi.ticket.mockResolvedValue({
    id: "t1",
    external_id: "LG-1",
    activity: "idle",
    artifacts: { logs: [], live: null },
  });
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "ticket-triage", stop }),
      label: "Ticket triage",
    }),
  );

  renderBar();

  const stopBtn = screen.getByRole("button", { name: "Stop" });
  expect(stopBtn).toBeEnabled();
  expect(screen.getByLabelText("Message this conversation")).toBeInTheDocument();
  expect(screen.queryByLabelText(/ask an aside/i)).not.toBeInTheDocument();
  expect(
    screen.queryByPlaceholderText("btw — ask about the run without interrupting it"),
  ).not.toBeInTheDocument();
  expect(screen.getByText("waiting…")).toBeInTheDocument();
  expect(screen.queryByText("working…")).not.toBeInTheDocument();
  expect(screen.getByRole("img", { name: "Baxter" })).toHaveAttribute(
    "data-baxter-state",
    "idle",
  );
});

it("keeps Stop on a wait while a pipeline run is working", async () => {
  mockApi.ticket.mockResolvedValue({
    id: "t1",
    external_id: "LG-1",
    activity: "running",
    artifacts: { logs: [], live: null },
  });
  mockResolver.mockReturnValue(
    bind({ session: waitingSession({ kind: "ticket-triage" }), label: "Ticket triage" }),
  );

  renderBar();

  expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
  expect(screen.getByLabelText("Message this conversation")).toBeInTheDocument();
});

it("stops a wait on empty Enter the way StudioChat stops an in-flight turn", () => {
  const stop = jest.fn().mockResolvedValue({});
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "baxter-home", stop }),
      label: "Baxter · loregarden",
      ticketId: null,
    }),
  );

  renderBar();
  fireEvent.keyDown(screen.getByLabelText("Message this conversation"), {
    key: "Enter",
    shiftKey: false,
  });

  expect(stop).toHaveBeenCalledTimes(1);
});

it("sends into a wait at once instead of holding the message until it ends", () => {
  const bound = waitingSession({ kind: "ticket-triage" });
  mockResolver.mockReturnValue(bind({ session: bound, label: "Ticket triage" }));

  renderBar();
  fireEvent.change(screen.getByLabelText("Message this conversation"), {
    target: { value: "is this stuck?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(bound.send).toHaveBeenCalledWith("is this stuck?", { autoApprove: false, skill: "" });
  expect(bound.stop).not.toHaveBeenCalled();
});

it("hands a plain message typed mid-turn to the server, which starts it when the turn ends", () => {
  const bound = session({ isBusy: true, runStatus: "running", queuesWhileBusy: true });
  mockResolver.mockReturnValue(bind({ session: bound, label: "Ticket triage" }));

  renderBar();
  fireEvent.change(screen.getByLabelText("Message this conversation"), {
    target: { value: "then look at the queue" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(bound.send).toHaveBeenCalledWith("then look at the queue", {
    autoApprove: false,
    skill: "",
    queueIfBusy: true,
  });
});

it("does not cancel a wait on Escape", () => {
  const stop = jest.fn().mockResolvedValue({});
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "baxter-home", stop }),
      label: "Baxter · loregarden",
      ticketId: null,
    }),
  );

  renderBar();
  openSheet();
  fireEvent.keyDown(screen.getByLabelText("Message this conversation"), { key: "Escape" });

  expect(stop).not.toHaveBeenCalled();
});

it("shows Stopping… and refuses a second click", () => {
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "baxter-home", isStopping: true }),
      label: "Baxter · loregarden",
      ticketId: null,
    }),
  );

  renderBar();

  const stopBtn = screen.getByRole("button", { name: "Stopping…" });
  expect(stopBtn).toBeDisabled();
});

it("keeps the composer typeable so /stop, /queue, and /note still work", () => {
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "baxter-home" }),
      label: "Baxter · loregarden",
      ticketId: null,
    }),
  );

  renderBar();
  const input = screen.getByLabelText("Message this conversation");
  expect(input).toBeEnabled();
  fireEvent.change(input, { target: { value: "/stop" } });
  expect(input).toHaveValue("/stop");
});

it("offers suggested prompts while waiting, since a pick starts its turn at once", () => {
  mockResolver.mockReturnValue(
    bind({
      session: waitingSession({ kind: "ticket-triage" }),
      label: "Ticket triage",
    }),
  );

  renderBar();
  openSheet();
  expect(screen.getByRole("button", { name: "What is blocking this ticket?" })).toBeEnabled();
});

it("shows a send failure without claiming the chat is gone", () => {
  mockResolver.mockReturnValue(
    bind({
      session: session({ error: "Failed to send message" }),
      label: "Ticket triage",
    }),
  );

  renderBar();

  expect(screen.getByText("Failed to send message")).toBeInTheDocument();
  expect(
    screen.queryByText(/conversation unavailable/i),
  ).not.toBeInTheDocument();
});

it("distinguishes an unavailable conversation from a failed send", () => {
  mockResolver.mockReturnValue(
    bind({ session: session({ loadError: true }), label: "Ticket triage" }),
  );

  renderBar();

  expect(screen.getByText(/conversation unavailable/i)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
});

it("says what to do when no screen owns a conversation", () => {
  mockResolver.mockReturnValue(bind({ session: null, label: "" }));

  renderBar();

  const input = screen.getByPlaceholderText(/open a ticket or a branch/i);
  expect(input).toBeDisabled();
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  expect(
    screen.queryByRole("button", { name: "Auto-approve" }),
  ).not.toBeInTheDocument();
});

describe("the run-logs toggle", () => {
  it("sends the log tail with the question when asked to", async () => {
    // The excerpt the removed logs composer used to prepend — the question is
    // about output the agent cannot otherwise see.
    const bound = session();
    mockResolver.mockReturnValue(
      bind({ session: bound, label: "Ticket triage" }),
    );

    renderBar();
    openSheet();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Run logs" })).toBeEnabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Run logs" }));
    fireEvent.change(
      screen.getByPlaceholderText("Message about this ticket…"),
      {
        target: { value: "why did this fail?" },
      },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(bound.send).toHaveBeenCalledWith(
      "Question about the run logs below:\n\n```\n10:00:00 ERR pytest exited 1\n```\n\nwhy did this fail?",
      { autoApprove: false, skill: "" },
    );
  });

  it("leaves the question alone while the toggle is off", () => {
    const bound = session();
    mockResolver.mockReturnValue(
      bind({ session: bound, label: "Ticket triage" }),
    );

    renderBar();
    fireEvent.change(
      screen.getByPlaceholderText("Message about this ticket…"),
      {
        target: { value: "why did this fail?" },
      },
    );
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(bound.send).toHaveBeenCalledWith("why did this fail?", {
      autoApprove: false,
      skill: "",
    });
  });

  it("cannot be armed on a ticket with no run output", async () => {
    mockApi.ticket.mockResolvedValue({
      id: "t1",
      external_id: "LG-1",
      artifacts: { logs: [], live: null },
    });
    mockResolver.mockReturnValue(
      bind({ session: session(), label: "Ticket triage" }),
    );

    renderBar();
    openSheet();

    await waitFor(() => expect(mockApi.ticket).toHaveBeenCalled());
    expect(screen.getByRole("button", { name: "Run logs" })).toBeDisabled();
  });

  it("stays off a branch conversation, which has no run log", () => {
    mockResolver.mockReturnValue(
      bind({
        session: session({ kind: "branch-triage" }),
        label: "Branch · feat/x",
        ticketId: null,
      }),
    );

    renderBar();

    expect(
      screen.queryByRole("button", { name: "Run logs" }),
    ).not.toBeInTheDocument();
  });
});

describe("a screen that composes for its own thread", () => {
  it("drops the chat half rather than offering a second composer", () => {
    // Home and /chat show the conversation and its composer already. The bar
    // repeating them is noise, and a disabled composer reading "open a ticket"
    // is worse — there is a conversation, and it is on the page.
    mockResolver.mockReturnValue(bind({ composedOnScreen: true, ticketId: null }));

    renderBar();

    expect(screen.queryByLabelText("Message this conversation")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Expand Baxter" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "History" })).not.toBeInTheDocument();
  });

  it("keeps the controls that belong to the screen, not to the chat", () => {
    mockResolver.mockReturnValue(bind({ composedOnScreen: true, ticketId: null }));

    renderBar();

    expect(screen.getByRole("button", { name: "Terminal" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Dock utility panel to the right" }),
    ).toBeInTheDocument();
  });

  it("keeps the model picker, which the page no longer draws", async () => {
    const setRuntime = jest.fn().mockResolvedValue({});
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        archive: {
          scope: "loregarden",
          sessionId: "s1",
          openSession: jest.fn(),
          startNewChat: jest.fn(),
          sendInNewChat: jest.fn().mockResolvedValue(undefined),
          forkSession: jest.fn().mockResolvedValue(undefined),
          forkFromMessage: jest.fn().mockResolvedValue(undefined),
        },
        model: model({ setRuntime }),
      }),
    );

    renderBar();
    fireEvent.click(await screen.findByRole("button", { name: /Model · Workspace default/i }));
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "cursor" } });
    fireEvent.change(screen.getByLabelText("Cursor model"), { target: { value: "gpt-5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(setRuntime).toHaveBeenCalledWith(
        expect.objectContaining({ cli_adapter: "cursor", cursor_model: "gpt-5" }),
      ),
    );
  });

  it("still offers the composer where there is simply no conversation", () => {
    // Binding nothing is not the same thing: Studio with no workspace picked
    // wants the bar to say what to open.
    mockResolver.mockReturnValue(bind({ session: null, label: "", ticketId: null }));

    renderBar();

    expect(screen.getByPlaceholderText(/open a ticket or a branch/i)).toBeInTheDocument();
  });
});

describe("the chat options", () => {
  const archive = (overrides = {}) => ({
    scope: "loregarden",
    sessionId: "s1",
    openSession: jest.fn(),
    startNewChat: jest.fn(),
    sendInNewChat: jest.fn().mockResolvedValue(undefined),
    forkSession: jest.fn().mockResolvedValue(undefined),
    forkFromMessage: jest.fn().mockResolvedValue(undefined),
    ...overrides,
  });

  it("stays off a conversation that keeps no past threads", () => {
    // A ticket's triage chat is the ticket's; there is no other one to open,
    // so a New chat button here would only be a control that does nothing.
    mockResolver.mockReturnValue(bind({ session: session(), label: "Ticket triage" }));

    renderBar();

    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "History" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Model ·/ })).not.toBeInTheDocument();
  });

  it("offers model settings for the omnibar Baxter conversation", async () => {
    mockResolver.mockReturnValue(
      bind({
        session: session({ kind: "baxter-home" }),
        label: "Baxter · loregarden",
        ticketId: null,
        archive: archive(),
        model: model(),
      }),
    );

    renderBar();
    openSheet();

    expect(await screen.findByRole("button", { name: /Model · Workspace default/i })).toBeInTheDocument();
  });

  it("sets the initiative planner's model from the bar on its plan page", async () => {
    // The planner keeps one conversation per initiative, so there is no archive
    // to carry the picker — the model binding stands on its own.
    const setRuntime = jest.fn().mockResolvedValue(undefined);
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        model: model({
          assistant: "the initiative planner",
          scopeLabel: "Initiative planner",
          workspaceSlug: "",
          setRuntime,
        }),
      }),
    );

    renderBar();
    const picker = await screen.findByRole("button", { name: /Model · Workspace default/i });
    expect(picker).toHaveAttribute("title", expect.stringMatching(/initiative planner/));
    // No workspace checked out yet: the global options, not some other workspace's.
    expect(mockApi.runtimeOptions).toHaveBeenCalledWith(undefined);
    fireEvent.click(picker);
    expect(screen.getByRole("dialog")).toHaveTextContent("Initiative planner");
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "cursor" } });
    fireEvent.change(screen.getByLabelText("Cursor model"), { target: { value: "gpt-5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(setRuntime).toHaveBeenCalledWith(
        expect.objectContaining({ cli_adapter: "cursor", cursor_model: "gpt-5" }),
      ),
    );
    expect(screen.queryByRole("button", { name: "New chat" })).not.toBeInTheDocument();
  });

  it("holds the model while a turn is running", async () => {
    mockResolver.mockReturnValue(
      bind({ composedOnScreen: true, ticketId: null, model: model({ isBusy: true }) }),
    );

    renderBar();

    expect(await screen.findByRole("button", { name: /Model · Workspace default/i })).toBeDisabled();
  });
});

describe("the shell switch", () => {
  it("toggles the terminal for the workspace on screen", () => {
    mockResolver.mockReturnValue(bind({ session: null, label: "" }));

    renderBar();
    fireEvent.click(screen.getByRole("button", { name: "Terminal" }));

    expect(useUiStore.getState().terminalOpen).toBe(true);
  });

  it("will not offer a shell with nowhere to run it", () => {
    mockResolver.mockReturnValue(bind({ session: null, label: "" }));
    mockTerminal.mockReturnValue({ workspaceSlug: "", agent: "" });

    renderBar();

    expect(screen.getByRole("button", { name: "Terminal" })).toBeDisabled();
  });
});

it("snaps the dock to the other edge", () => {
  mockResolver.mockReturnValue(bind({ session: null, label: "" }));

  renderBar();
  fireEvent.click(
    screen.getByRole("button", { name: "Dock utility panel to the right" }),
  );

  expect(useUiStore.getState().utilityDockEdge).toBe("right");
});

describe("advisory rails", () => {
  it("warns when the bound conversation can only answer", () => {
    mockResolver.mockReturnValue(
      bind({ session: session({ canAct: false }), label: "Ticket triage" }),
    );

    renderBar();

    expect(screen.getByText("advisory")).toBeInTheDocument();
  });

  it("says the conversation can act rather than going quiet", () => {
    // The badge is persistent on purpose: an absent badge reads as "still
    // loading", so "can act" is stated as plainly as "advisory".
    mockResolver.mockReturnValue(
      bind({ session: session({ canAct: true }), label: "Ticket triage" }),
    );

    renderBar();

    expect(screen.queryByText("advisory")).not.toBeInTheDocument();
    expect(screen.getByText("can act")).toBeInTheDocument();
  });
});

describe("suggestions on a screen that composes for its own thread", () => {
  function prompts(overrides: Partial<ScreenPrompts> = {}): ScreenPrompts {
    return {
      kind: "baxter-home",
      messages: [],
      isBusy: false,
      unavailable: false,
      replyPath: "/chat",
      send: jest.fn(),
      ...overrides,
    };
  }

  function renderAt(pathname: string) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[pathname]}>
          <AppActionBar />
          <Routes>
            <Route path="*" element={<LocationProbe />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("leaves them to the chat page, which offers them under its own composer", () => {
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        screenPrompts: prompts(),
      }),
    );

    renderAt("/chat");

    expect(
      screen.queryByRole("button", { name: "What should I work on next?" }),
    ).not.toBeInTheDocument();
  });

  it("takes a pick made on Home to the chat page, where the reply is drawn", () => {
    const send = jest.fn();
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        screenPrompts: prompts({ send }),
      }),
    );

    renderAt("/");
    fireEvent.click(screen.getByRole("button", { name: "What should I work on next?" }));

    expect(send).toHaveBeenCalledWith("What should I work on next?");
    expect(screen.getByTestId("location")).toHaveTextContent("/chat");
  });

  it("disables them while a turn is in flight", () => {
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        screenPrompts: prompts({ isBusy: true }),
      }),
    );

    renderAt("/");

    expect(screen.getByRole("button", { name: "What should I work on next?" })).toBeDisabled();
  });

  it("disables them when the conversation cannot take a message", () => {
    const send = jest.fn();
    mockResolver.mockReturnValue(
      bind({
        composedOnScreen: true,
        ticketId: null,
        screenPrompts: prompts({ unavailable: true, send }),
      }),
    );

    renderAt("/");
    const button = screen.getByRole("button", { name: "What should I work on next?" });
    fireEvent.click(button);

    expect(button).toBeDisabled();
    expect(send).not.toHaveBeenCalled();
  });
});

describe("Baxter's modes, seen from the bar", () => {
  function agents(overrides: Partial<ChatAgents> = {}): ChatAgents {
    return {
      options: [
        { id: "planner", label: "Plan", description: "Dates and pace" },
        { id: "baxter", label: "Triage", description: "The tickets underneath" },
      ],
      active: "planner",
      select: jest.fn(),
      ...overrides,
    };
  }

  function bindPlanner(overrides: Partial<ReturnType<typeof useActiveChatSession>> = {}) {
    return bind({
      session: session({ kind: "initiative-planner", id: "init1" }),
      label: "init-tinkercg-build-1",
      ticketId: null,
      agents: agents(),
      assistantLabel: "Baxter",
      promptKind: INITIATIVE_PLANNING,
      ...overrides,
    });
  }

  it("leaves the mode switch to the dock's head", () => {
    // The bar is one line on every page; the mode belongs with the thread it
    // switches, which the dock head carries.
    mockResolver.mockReturnValue(bindPlanner());
    renderBar();

    expect(screen.queryByRole("radiogroup")).not.toBeInTheDocument();
  });

  it("composes for the bound mode, with its openers, and names Baxter", () => {
    const bound = session({ kind: "initiative-planner", id: "init1" });
    mockResolver.mockReturnValue(bindPlanner({ session: bound }));
    renderBar();

    expect(screen.getByRole("button", { name: "Expand Baxter" })).toBeInTheDocument();
    openSheet();
    const [opener] = TRY_ASKING[INITIATIVE_PLANNING];
    fireEvent.click(screen.getByRole("button", { name: opener }));
    expect(bound.send).toHaveBeenCalledWith(opener, expect.objectContaining({ autoApprove: false }));
    expect(
      screen.queryByRole("button", { name: TRY_ASKING[INITIATIVE_TRIAGE][0] }),
    ).not.toBeInTheDocument();
  });

  it("says why the agent cannot take a message rather than offering a dead composer", () => {
    mockResolver.mockReturnValue(
      bindPlanner({ composerBlocked: "Attach a milestone to this initiative, then the planner can schedule it" }),
    );
    renderBar();

    const input = screen.getByPlaceholderText(/Attach a milestone/);
    expect(input).toBeDisabled();
    // A disabled composer takes no focus, so its sheet of one-click replies
    // never opens: no dead buttons. Baxter still opens, so the dock head's mode
    // switch stays reachable.
    expect(
      screen.queryByRole("button", { name: TRY_ASKING[INITIATIVE_PLANNING][0] }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Expand Baxter" })).toBeEnabled();
  });
});

describe("attachments in the bar", () => {
  const file = () => new File(["hello"], "notes.txt", { type: "text/plain" });

  it("sends attached files with a Baxter turn", async () => {
    const send = jest.fn().mockResolvedValue({});
    mockResolver.mockReturnValue(
      bind({ ticketId: null, session: session({ kind: "baxter-home", id: "s1", send }) }),
    );

    renderBar();
    fireEvent.paste(screen.getByLabelText("Message this conversation"), {
      clipboardData: { files: [file()] },
    });
    expect(await screen.findByText("notes.txt")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(send).toHaveBeenCalledWith(
      "",
      expect.objectContaining({ files: [expect.objectContaining({ name: "notes.txt" })] }),
    );
    await waitFor(() => expect(screen.queryByText("notes.txt")).not.toBeInTheDocument());
  });

  it("offers no paperclip on a thread with no attachments endpoint", () => {
    mockResolver.mockReturnValue(bind({ session: session() }));

    renderBar();

    expect(screen.getByLabelText("Message this conversation")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Attach files" })).not.toBeInTheDocument();
  });
});

function LocationProbe() {
  const { pathname } = useLocation();
  return <span data-testid="location">{pathname}</span>;
}
