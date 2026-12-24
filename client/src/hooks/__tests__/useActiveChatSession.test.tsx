import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { api } from "../../api/client";
import { reviewApi } from "../../api/reviewApi";
import { ticketContext, useActiveChatSession } from "../useActiveChatSession";
import { INITIATIVE_PLANNING, INITIATIVE_TRIAGE } from "../../lib/dockChatPrompts";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useTicketRefStore } from "../../state/ticketRefStore";
import { useUiStore } from "../../state/uiStore";

jest.mock("../../api/client", () => ({
  // Named export, not just `api`: the Baxter session narrows load failures with
  // `instanceof ApiError`, which throws on an undefined right-hand side.
  ApiError: class ApiError extends Error {},
  api: {
    triage: jest.fn().mockResolvedValue({ messages: [], run_status: "idle" }),
    approvals: jest.fn().mockResolvedValue([]),
    ticket: jest.fn().mockResolvedValue({
      external_id: "lg-external-harness-1413",
      workflow_stage_key: "test-design",
      branch: "",
    }),
    initiatives: jest.fn().mockResolvedValue([
      { id: "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb", external_id: "init-tinkercg-build-1" },
    ]),
    sendTriageMessage: jest.fn().mockResolvedValue({}),
    workspaces: jest.fn().mockResolvedValue([{ slug: "loregarden", name: "Loregarden" }]),
    baxterChatSession: jest.fn().mockResolvedValue({
      messages: [],
      runtime: {
        cli_adapter: "default",
        claude_model: "",
        cursor_model: "",
        codex_model: "",
        lmstudio_base_url: "",
        lmstudio_model: "",
        claude_effort: "",
        cursor_effort: "",
        lmstudio_effort: "",
      },
      run_status: "idle",
    }),
    plannerChat: jest.fn().mockResolvedValue({
      initiative_id: "init-tinkercg-build-1",
      messages: [],
      active_turn_id: null,
      runtime: {
        cli_adapter: "claude",
        claude_model: "opus",
        cursor_model: "",
        codex_model: "",
        lmstudio_base_url: "",
        lmstudio_model: "",
        claude_effort: "",
        cursor_effort: "",
        lmstudio_effort: "",
      },
      workspace_slug: "tinkercg",
    }),
    initiativePlan: jest.fn().mockResolvedValue({ milestones: [{ id: "m1" }] }),
    createBaxterChatSession: jest.fn().mockResolvedValue({ id: "thread-1", mode: "general", messages: [] }),
    setBaxterChatMode: jest.fn().mockResolvedValue({ id: "thread-1", mode: "research", messages: [] }),
  },
}));
jest.mock("../../api/reviewApi", () => ({
  ...jest.requireActual("../../api/reviewApi"),
  reviewApi: { queue: jest.fn() },
}));
jest.mock("../../lib/branchTriageApi", () => ({
  fetchBranchChat: jest.fn().mockResolvedValue({ messages: [], run_status: "idle" }),
  sendBranchChatMessage: jest.fn().mockResolvedValue({}),
}));

function wrapperFor(path: string) {
  return function Wrapper({ children }: { children: ReactNode }) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return (
      <QueryClientProvider client={client}>
        {/* Mirrors the real tree: the dock mounts *above* <Routes>, so no
            route has matched where the resolver runs. */}
        <MemoryRouter initialEntries={[path]}>
          {children}
          <Routes>
            <Route path="/tickets/:ticketId/:tab" element={<div />} />
            <Route path="*" element={<div />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    );
  };
}

beforeEach(() => {
  useUiStore.setState({
    branchTriageWorkspaceSlug: "",
    branchTriageBranch: "",
    chatScope: "loregarden",
  });
});

it("binds to the ticket named in the path, and names its id and stage", async () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/41aac2d7-26a6-4f0b-988a-fc220d8dfa6c/diff"),
  });

  expect(result.current.session?.kind).toBe("ticket-triage");
  expect(result.current.session?.id).toBe("41aac2d7-26a6-4f0b-988a-fc220d8dfa6c");
  // Baxter answers here too; the context line says which run he is reading.
  expect(result.current.assistantLabel).toBe("Baxter");
  await waitFor(() => expect(result.current.label).toBe("lg-external-harness-1413 · test-design"));
  // Full-size, a ticket's thread is its Chat view, with the ticket's cards beside it.
  expect(result.current.maximisePath).toBe("/tickets/41aac2d7-26a6-4f0b-988a-fc220d8dfa6c/chat");
});

it("composes on a ticket's Chat view for that ticket's thread, so the dock draws no second one", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/41aac2d7-26a6-4f0b-988a-fc220d8dfa6c/chat"),
  });

  expect(result.current.composedOnScreen).toBe(true);
  expect(result.current.session).toBeNull();
  expect(result.current.screenPrompts?.kind).toBe("ticket-triage");
  expect(result.current.screenPrompts?.replyPath).toBe("/tickets/41aac2d7-26a6-4f0b-988a-fc220d8dfa6c/chat");
});

describe("ticketContext", () => {
  it("is the id and the stage", () => {
    expect(ticketContext({ external_id: "lg-a-1", workflow_stage_key: "implement" })).toBe(
      "lg-a-1 · implement",
    );
  });

  it("is the id alone on a ticket with no stage", () => {
    expect(ticketContext({ external_id: "lg-a-1", workflow_stage_key: "" })).toBe("lg-a-1");
  });

  it("is empty until the ticket loads", () => {
    expect(ticketContext(undefined)).toBe("");
  });

  it("says landing, not done, while an orchestration lands the work", () => {
    const stages = [{ key: "gate" }, { key: "done" }] as never;
    const active_orchestration = { current_stage_key: "done" } as never;
    expect(
      ticketContext({ external_id: "lg-a-1", workflow_stage_key: "done", stages, active_orchestration }),
    ).toBe("lg-a-1 · landing");
    // Nothing live on it: the stage key, as before.
    expect(ticketContext({ external_id: "lg-a-1", workflow_stage_key: "done", stages })).toBe("lg-a-1 · done");
  });
});

it("offers no branch of its own for a ticket that ships in its tree's PR", async () => {
  jest.mocked(api.ticket).mockResolvedValueOnce({
    external_id: "lg-machine-resource-1923",
    workflow_stage_key: "done",
    branch: "ticket-loregarden-lg-machine-resource-1",
    ships_with: "integration/lg-machine-resource-854",
  } as never);
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/a3a0ea7d-0818-40ff-bfc9-0e7f5419cfbf/pr"),
  });

  await waitFor(() => expect(result.current.label).toBe("lg-machine-resource-1923 · done"));
  // A non-null branch is what puts "Commit, push, and open a PR" in the dock.
  expect(result.current.branch).toBeNull();
});

it("reads the ticket from the path, not from route params", () => {
  // useParams is empty above <Routes>; a params-based resolver would silently
  // bind to nothing here and the dock would never open on a ticket.
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/9f3d1c02-7b64-4a51-9d8e-2c5b7a10ef33/logs"),
  });

  expect(result.current.session?.id).toBe("9f3d1c02-7b64-4a51-9d8e-2c5b7a10ef33");
});

it("binds to nothing while a shareable id is still being resolved", () => {
  // A ticket route also accepts `lor-mcp-gateway-142`, which TicketRouteResolver
  // swaps for the UUID. Binding the dock to the ref in between would have it
  // fetch triage and asides under an id no endpoint accepts.
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/lor-mcp-gateway-142/diff"),
  });

  expect(result.current.session?.kind).not.toBe("ticket-triage");
});

it("binds to the branch conversation on the branch-triage screen", () => {
  useUiStore.setState({ branchTriageWorkspaceSlug: "loregarden", branchTriageBranch: "feat/x" });

  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/branch-triage"),
  });

  expect(result.current.session?.kind).toBe("branch-triage");
  expect(result.current.label).toBe("loregarden · feat/x");
});

it("binds to nothing when the branch screen has no branch selected", () => {
  useUiStore.setState({ branchTriageWorkspaceSlug: "loregarden", branchTriageBranch: "" });

  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/branch-triage"),
  });

  expect(result.current.session).toBeNull();
});

it("falls back to the workspace Baxter thread on a screen that owns no conversation", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/studio/agents"),
  });

  expect(result.current.session?.kind).toBe("baxter-home");
  expect(result.current.label).toBe("loregarden");
  // The same thread `/chat` shows, so the dock can open it full-page.
  expect(result.current.maximisePath).toBe("/chat");
});

it("offers the workspace thread's two modes and switches it to research", async () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/studio/agents"),
  });

  expect(result.current.agents?.options.map((option) => option.id)).toEqual(["general", "research"]);
  expect(result.current.agents?.active).toBe("general");
  act(() => result.current.agents?.select("research"));

  await waitFor(() =>
    expect(api.setBaxterChatMode).toHaveBeenCalledWith("loregarden", "thread-1", "research"),
  );
});

it("falls back to Baxter on the queue screen too", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/queue"),
  });

  expect(result.current.session?.kind).toBe("baxter-home");
});

it("binds to nothing on the Baxter chat screen, which composes for itself", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/chat"),
  });

  expect(result.current.session).toBeNull();
  expect(result.current.composedOnScreen).toBe(true);
  // The archive still rides along: the bar draws the model picker there.
  expect(result.current.archive?.scope).toBe("loregarden");
});

it("binds to nothing on Home, whose hero is the way into the same thread", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/"),
  });

  expect(result.current.session).toBeNull();
  expect(result.current.composedOnScreen).toBe(true);
});

it("binds the planner as Baxter's plan mode on an initiative plan page, and offers the switch", async () => {
  const uuid = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
  useTicketRefStore.setState({ uuidByRef: { "init-tinkercg-build-1": uuid }, refByUuid: {} });
  try {
    const { result } = renderHook(() => useActiveChatSession(), {
      wrapper: wrapperFor("/initiatives/init-tinkercg-build-1"),
    });

    // The bar composes for the planner: the page no longer draws a chat.
    expect(result.current.composedOnScreen).toBe(false);
    expect(result.current.session?.kind).toBe("initiative-planner");
    // One assistant: the planner is a mode of Baxter, not a second name.
    expect(result.current.assistantLabel).toBe("Baxter");
    expect(result.current.agents?.options.map((o) => o.label)).toEqual(["Plan", "Triage"]);
    expect(result.current.maximisePath).toBeNull();
    expect(result.current.promptKind).toBe(INITIATIVE_PLANNING);
    expect(result.current.agents?.active).toBe("planner");
    expect(result.current.agents?.options.map((o) => o.id)).toEqual(["planner", "baxter"]);
    // No archive: the planner keeps one conversation per initiative.
    expect(result.current.archive).toBeNull();

    await waitFor(() => expect(result.current.model?.runtime.claude_model).toBe("opus"));
    expect(result.current.model?.scopeLabel).toBe("Baxter · plan");
    await waitFor(() => expect(result.current.label).toBe("init-tinkercg-build-1"));
    // Options come from the workspace the planner runs in, not the chat workspace.
    expect(result.current.model?.workspaceSlug).toBe("tinkercg");
    // By the UUID the page uses: the planner endpoint 404s on the shareable ref.
    expect(api.plannerChat).toHaveBeenCalledWith(uuid);
    expect(api.plannerChat).not.toHaveBeenCalledWith("init-tinkercg-build-1");
    await waitFor(() => expect(api.initiativePlan).toHaveBeenCalledWith(uuid));
    expect(result.current.composerBlocked).toBeNull();
  } finally {
    useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  }
});

it("blocks the planner's composer, saying why, while the initiative has no milestone", async () => {
  const uuid = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
  useTicketRefStore.setState({ uuidByRef: { "init-tinkercg-build-1": uuid }, refByUuid: {} });
  (api.initiativePlan as jest.Mock).mockResolvedValueOnce({ milestones: [] });
  try {
    const { result } = renderHook(() => useActiveChatSession(), {
      wrapper: wrapperFor("/initiatives/init-tinkercg-build-1"),
    });

    await waitFor(() => expect(result.current.composerBlocked).toMatch(/milestone/));
  } finally {
    useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  }
});

it("binds Baxter's initiative thread when the operator switches to Baxter", async () => {
  const uuid = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
  useTicketRefStore.setState({ uuidByRef: { "init-tinkercg-build-1": uuid }, refByUuid: {} });
  useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: { [uuid]: "bx1" } });
  try {
    const { result } = renderHook(() => useActiveChatSession(), {
      wrapper: wrapperFor("/initiatives/init-tinkercg-build-1"),
    });

    act(() => result.current.agents?.select("baxter"));

    expect(useInitiativeAgentStore.getState().agent).toBe("baxter");
    expect(result.current.session?.kind).toBe("baxter-home");
    expect(result.current.assistantLabel).toBe("Baxter");
    expect(result.current.model?.scopeLabel).toBe("Baxter · initiative triage");
    expect(result.current.promptKind).toBe(INITIATIVE_TRIAGE);
    // Its own archive, in the initiative's scope rather than the workspace's.
    expect(result.current.archive?.scope).toBe(`@initiative:${uuid}`);
    // The thread filed under the UUID, read in the initiative's scope.
    await waitFor(() => expect(api.baxterChatSession).toHaveBeenCalledWith(`@initiative:${uuid}`, "bx1"));
  } finally {
    useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: {} });
    useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  }
});

it("opens initiative triage full-page as the initiative's Drive view, not /chat", async () => {
  const uuid = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
  useTicketRefStore.setState({
    uuidByRef: { "init-tinkercg-build-1": uuid },
    refByUuid: { [uuid]: "init-tinkercg-build-1" },
  });
  useInitiativeAgentStore.setState({ agent: "baxter", baxterSessionByInitiative: { [uuid]: "bx1" } });
  try {
    const { result } = renderHook(() => useActiveChatSession(), {
      wrapper: wrapperFor("/initiatives/init-tinkercg-build-1"),
    });

    expect(result.current.maximisePath).toBe("/initiatives/init-tinkercg-build-1/drive");
  } finally {
    useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: {} });
    useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  }
});

it("composes on the Drive view for the initiative's own thread, whatever mode the dock was in", async () => {
  const uuid = "6402cb6c-1d41-459f-af5e-8ad1c4dab5fb";
  useTicketRefStore.setState({ uuidByRef: { "init-tinkercg-build-1": uuid }, refByUuid: {} });
  useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: { [uuid]: "bx1" } });
  try {
    const { result } = renderHook(() => useActiveChatSession(), {
      wrapper: wrapperFor("/initiatives/init-tinkercg-build-1/drive"),
    });

    expect(result.current.composedOnScreen).toBe(true);
    expect(result.current.session).toBeNull();
    expect(result.current.archive?.scope).toBe(`@initiative:${uuid}`);
    expect(result.current.screenPrompts?.kind).toBe(INITIATIVE_TRIAGE);
    await waitFor(() => expect(api.baxterChatSession).toHaveBeenCalledWith(`@initiative:${uuid}`, "bx1"));
  } finally {
    useInitiativeAgentStore.setState({ agent: "planner", baxterSessionByInitiative: {} });
    useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  }
});

it("asks for no planner conversation until the initiative's shareable id resolves", () => {
  useTicketRefStore.setState({ uuidByRef: {}, refByUuid: {} });
  (api.plannerChat as jest.Mock).mockClear();
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/initiatives/init-pre-tinkercg-3"),
  });

  // Still the planner's page: the workspace Baxter thread stays off it, and
  // there is nothing to send to until the id resolves.
  expect(result.current.session).toBeNull();
  expect(result.current.agents?.active).toBe("planner");
  expect(api.plannerChat).not.toHaveBeenCalled();
});

it("asks for no planner conversation off an initiative page", () => {
  (api.plannerChat as jest.Mock).mockClear();
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/queue"),
  });

  expect(result.current.model?.scopeLabel).toBe("Baxter");
  expect(api.plannerChat).not.toHaveBeenCalled();
});

it("keeps Baxter's composer on the initiative suggestions page, which has no planner", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/initiatives/suggest"),
  });

  expect(result.current.composedOnScreen).toBe(false);
  expect(result.current.session?.kind).toBe("baxter-home");
});

it("distinguishes a screen composing for itself from one with no conversation", () => {
  // Both bind nothing; only one should lose the composer. Branch triage with no
  // branch picked still wants the bar to say what to open.
  useUiStore.setState({ branchTriageWorkspaceSlug: "loregarden", branchTriageBranch: "" });

  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/branch-triage"),
  });

  expect(result.current.composedOnScreen).toBe(false);
});

it("offers the archive on a screen bound to the Baxter thread", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/queue"),
  });

  expect(result.current.archive?.scope).toBe("loregarden");
});

it("keeps the archive off a ticket conversation, which has no other thread", () => {
  const { result } = renderHook(() => useActiveChatSession(), {
    wrapper: wrapperFor("/tickets/41aac2d7-26a6-4f0b-988a-fc220d8dfa6c/diff"),
  });

  expect(result.current.archive).toBeNull();
});

describe("on the review page", () => {
  const queue = reviewApi.queue as jest.Mock;
  const gate = (n: number) => ({ approval: { id: `appr-${n}` }, ticket: { id: `t-${n}` } });
  const build = (ref: string, ...ns: number[]) => ({ workspace_slug: "blobert", ref, items: ns.map(gate) });

  beforeEach(() => {
    queue.mockReset();
    queue.mockResolvedValue({ total: 3, builds: [build("integration/a", 1, 2), build("loregarden/b", 3)] });
  });

  it.each([
    ["/review", "t-1"],
    ["/review?build=blobert%3Aintegration%2Fa&item=1", "t-2"],
    ["/review?build=blobert%3Aloregarden%2Fb&item=0", "t-3"],
    ["/review?approval=appr-3", "t-3"],
  ])("binds to the ticket %s shows", async (path, ticketId) => {
    const { result } = renderHook(() => useActiveChatSession(), { wrapper: wrapperFor(path) });

    await waitFor(() => expect(result.current.ticketId).toBe(ticketId));
    expect(result.current.session?.kind).toBe("ticket-triage");
    expect(result.current.session?.id).toBe(ticketId);
  });

  it("asks for the queue the page is showing", async () => {
    const { result } = renderHook(() => useActiveChatSession(), { wrapper: wrapperFor("/review?workspace=blobert") });

    await waitFor(() => expect(result.current.ticketId).toBe("t-1"));
    expect(queue).toHaveBeenCalledWith("blobert");
  });

  it("offers no conversation until it knows which ticket is shown", () => {
    queue.mockReturnValue(new Promise(() => {}));
    const { result } = renderHook(() => useActiveChatSession(), { wrapper: wrapperFor("/review") });

    expect(result.current.session).toBeNull();
    expect(result.current.composerBlocked).toMatch(/under review/);
  });

  it.each([
    ["nothing is waiting", () => queue.mockResolvedValue({ total: 0, builds: [] })],
    ["the queue did not load", () => queue.mockRejectedValue(new Error("down"))],
  ])("offers the workspace chat when %s", async (_why, arrange) => {
    arrange();
    const { result } = renderHook(() => useActiveChatSession(), { wrapper: wrapperFor("/review") });

    await waitFor(() => expect(result.current.session?.kind).toBe("baxter-home"));
    expect(result.current.ticketId).toBeNull();
  });

  it("leaves the queue alone on every other screen", () => {
    renderHook(() => useActiveChatSession(), { wrapper: wrapperFor("/console") });

    expect(queue).not.toHaveBeenCalled();
  });
});
