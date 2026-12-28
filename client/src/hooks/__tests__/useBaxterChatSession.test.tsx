/**
 * Which session id each of this hook's mutations targets, and what the binding
 * reports while one of them is in flight.
 *
 * This is the prevention test for lg-new-chat-2962: the Home hand-off landed in
 * the conversation the operator had just left because `sendMessage` reads
 * `let id = sessionId` from the hook's closure, and nothing enumerated which
 * thread each send actually names. One test per *path*, not one per surface, so
 * a later path added without a target of its own is visible here.
 */
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { useCallback, useState, type ReactNode } from "react";

import { baxterChatApi } from "../../api/baxterChatApi";
import { ApiError, api, type BaxterChatSnapshot } from "../../api/client";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { useUiStore } from "../../state/uiStore";
import {
  baxterChatSessionsKey,
  useBaxterChatSession,
  useBaxterChatSessionAt,
} from "../useBaxterChatSession";

jest.mock("../../api/client", () => {
  const actual = jest.requireActual("../../api/client");
  return {
    ...actual,
    api: {
      ...actual.api,
      baxterChatSessions: jest.fn(),
      baxterChatSession: jest.fn(),
      createBaxterChatSession: jest.fn(),
      sendBaxterChatMessage: jest.fn(),
      setBaxterChatRuntime: jest.fn(),
      setBaxterChatMode: jest.fn(),
      uploadBaxterChatAttachment: jest.fn(),
      stopBaxterChatTurn: jest.fn(),
      deleteBaxterChatSession: jest.fn(),
    },
  };
});

jest.mock("../../api/baxterChatApi", () => ({
  baxterChatApi: { forkSession: jest.fn() },
}));

const mockedApi = api as jest.Mocked<typeof api>;
const forkSessionMock = baxterChatApi.forkSession as jest.MockedFunction<
  typeof baxterChatApi.forkSession
>;

const SCOPE = "loregarden";
/** The thread the operator left open — the one every Home turn used to land in. */
const PRIOR_ID = "prior-thread";

function snapshot(overrides: Partial<BaxterChatSnapshot> & { id: string }): BaxterChatSnapshot {
  return {
    workspace_id: "w1",
    scope: "workspace",
    initiative_id: null,
    host_workspace_slug: SCOPE,
    mode: "general",
    focus: { all_workspaces: false, workspaces: [], initiatives: [] },
    feature: null,
    chat_branch: null,
    title: "Prior conversation",
    messages: [],
    pending_approvals: [],
    runtime: DEFAULT_RUNTIME,
    run_status: "idle",
    active_turn_id: null,
    created_at: "2026-12-01T09:00:00.000Z",
    updated_at: "2026-12-01T09:00:00.000Z",
    ...overrides,
  } as BaxterChatSnapshot;
}

/** A promise a test resolves itself, for holding one call pending. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function Wrapper({ children }: { children: ReactNode }) {
  const [client] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  );
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

/**
 * The hook with the caller holding the id, which is the shape the initiative
 * thread uses (`useInitiativeBaxterSession.ts:28`) and the shape the store-backed
 * `useBaxterChatSession` delegates to. Also exposes the archive query, so a
 * refresh of the listing is observable as a real refetch rather than as a spy
 * on `invalidateQueries`.
 */
function useChatAt(initialId: string) {
  const [sessionId, setSessionId] = useState(initialId);
  const openSession = useCallback((id: string) => setSessionId(id), []);
  const chat = useBaxterChatSessionAt(SCOPE, sessionId, openSession);
  const archive = useQuery({
    queryKey: baxterChatSessionsKey(SCOPE),
    queryFn: () => api.baxterChatSessions(SCOPE),
  });
  return { chat, archive, sessionId };
}

function renderChatAt(initialId = PRIOR_ID) {
  return renderHook(() => useChatAt(initialId), { wrapper: Wrapper });
}

beforeEach(() => {
  // Reset, not clear: `mockImplementationOnce` queues survive `clearAllMocks`,
  // so one test's unconsumed once-implementation would otherwise answer the
  // next test's first call. That leak is silent and reads as a real failure.
  jest.resetAllMocks();
  useUiStore.setState({ baxterChatSessionId: "" });
  mockedApi.baxterChatSessions.mockResolvedValue([]);
  mockedApi.baxterChatSession.mockImplementation(async (_scope, id) =>
    snapshot({ id, messages: [{ id: "m1", role: "user", content: "earlier" }] } as never),
  );
  mockedApi.createBaxterChatSession.mockImplementation(async () =>
    snapshot({ id: "created-1", title: "New chat", messages: [] }),
  );
  mockedApi.sendBaxterChatMessage.mockImplementation(async (_scope, id, content) =>
    snapshot({ id, messages: [{ id: "m9", role: "user", content }] } as never),
  );
  mockedApi.setBaxterChatRuntime.mockResolvedValue(DEFAULT_RUNTIME);
  mockedApi.setBaxterChatMode.mockImplementation(async (_scope, id) => snapshot({ id }));
  mockedApi.uploadBaxterChatAttachment.mockImplementation(async (_scope, _id, file) => ({
    id: `att-${file.name}`,
    name: file.name,
    mime: file.type,
    size: file.size,
    kind: "text",
  }));
});

/**
 * AC1 / AC4 / AC9. The enumeration: every mutation that reaches the server with
 * a session id, and which id that is. A new send path with no row here is the
 * defect this ticket fixed, written down.
 *
 * Weakness this kills: routing the Home hand-off through a mutation that reads
 * the held id (`send`) rather than the created one. A page test alone cannot
 * tell the two apart once both end in a POST.
 */
test("every send path targets the session it names", async () => {
  const { result } = renderChatAt(PRIOR_ID);
  await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

  // `send` continues the open thread: the held id, never a fresh one.
  await act(async () => {
    await result.current.chat.send("continue this one");
  });
  expect(mockedApi.sendBaxterChatMessage).toHaveBeenLastCalledWith(
    SCOPE,
    PRIOR_ID,
    "continue this one",
    "",
    [],
    undefined,
    false,
  );
  expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();

  // `sendInNewChat` creates the target first and sends into *that*, so the
  // held id is never the POST's subject.
  await act(async () => {
    await result.current.chat.sendInNewChat("start a new one");
  });
  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
  // Only the first three arguments are this criterion's subject; what the turn
  // carries beyond them is AC6's.
  expect(mockedApi.sendBaxterChatMessage.mock.lastCall?.slice(0, 3)).toEqual([
    SCOPE,
    "created-1",
    "start a new one",
  ]);
  // And it moved the binding onto the created thread, which is what makes a
  // retry after a failed POST reach the session that already exists (AC11).
  await waitFor(() => expect(result.current.sessionId).toBe("created-1"));

  // A fork copies the open thread and then sends on the *copy*: the branch's
  // id, never the thread it branched from.
  forkSessionMock.mockResolvedValue(snapshot({ id: "fork-1", messages: [] }) as never);
  await act(async () => {
    await result.current.chat.forkSession("first turn on the branch");
  });
  expect(forkSessionMock).toHaveBeenLastCalledWith(SCOPE, "created-1", "");
  expect(mockedApi.sendBaxterChatMessage.mock.lastCall?.slice(0, 3)).toEqual([
    SCOPE,
    "fork-1",
    "first turn on the branch",
  ]);
  await waitFor(() => expect(result.current.sessionId).toBe("fork-1"));

  // The two settings writes target the open thread, not a new one.
  await act(async () => {
    await result.current.chat.setRuntime(DEFAULT_RUNTIME);
  });
  expect(mockedApi.setBaxterChatRuntime).toHaveBeenLastCalledWith(
    SCOPE,
    "fork-1",
    DEFAULT_RUNTIME,
  );
  await act(async () => {
    await result.current.chat.setMode("research");
  });
  expect(mockedApi.setBaxterChatMode).toHaveBeenLastCalledWith(SCOPE, "fork-1", "research");

  // Stopping stops the thread it is bound to.
  mockedApi.stopBaxterChatTurn.mockResolvedValue(snapshot({ id: "fork-1" }));
  await act(async () => {
    await result.current.chat.stop();
  });
  expect(mockedApi.stopBaxterChatTurn).toHaveBeenLastCalledWith(SCOPE, "fork-1");
});

/** AC1. A send with nothing bound still creates lazily — and only then. */
test("send on an unbound thread creates one session and sends into it", async () => {
  const { result } = renderChatAt("");
  // AC3 at the hook: mounting with no thread touches nothing.
  expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();
  expect(mockedApi.baxterChatSession).not.toHaveBeenCalled();

  await act(async () => {
    await result.current.chat.send("first turn");
  });

  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
  expect(mockedApi.sendBaxterChatMessage).toHaveBeenLastCalledWith(
    SCOPE,
    "created-1",
    "first turn",
    "",
    [],
    undefined,
    false,
  );
});

describe("sendInNewChat carries attachments (AC6)", () => {
  test("uploads every file against the created id, in order, before the turn", async () => {
    const first = new File(["a"], "first.log", { type: "text/plain" });
    const second = new File(["b"], "second.log", { type: "text/plain" });
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    await act(async () => {
      await result.current.chat.sendInNewChat("look at these", { files: [first, second] });
    });

    expect(mockedApi.uploadBaxterChatAttachment.mock.calls).toEqual([
      [SCOPE, "created-1", first],
      [SCOPE, "created-1", second],
    ]);
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenLastCalledWith(
      SCOPE,
      "created-1",
      "look at these",
      "",
      ["att-first.log", "att-second.log"],
      undefined,
      false,
    );
  });

  /**
   * Weakness this kills: uploading to the *held* id while POSTing to the created
   * one. The turn would still carry two attachment ids, so an
   * ids-only assertion passes while the files were filed under the previous
   * conversation.
   */
  test("never uploads against the session the operator left", async () => {
    const file = new File(["a"], "trace.log", { type: "text/plain" });
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    await act(async () => {
      await result.current.chat.sendInNewChat("what broke?", { files: [file] });
    });

    expect(mockedApi.uploadBaxterChatAttachment).not.toHaveBeenCalledWith(
      SCOPE,
      PRIOR_ID,
      expect.anything(),
    );
  });

  /**
   * Weakness this kills: `Promise.all` over the uploads. The ids would still
   * arrive, and with resolved mocks the order would usually look right, so only
   * holding the first upload open can tell sequential from parallel.
   */
  test("uploads one at a time, so a large first file does not race the second", async () => {
    const held = deferred<{ id: string; name: string; mime: string; size: number; kind: string }>();
    const first = new File(["a"], "first.log", { type: "text/plain" });
    const second = new File(["b"], "second.log", { type: "text/plain" });
    mockedApi.uploadBaxterChatAttachment.mockImplementationOnce(() => held.promise as never);

    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    let settled = false;
    await act(async () => {
      void result.current.chat
        .sendInNewChat("two files", { files: [first, second] })
        .then(() => {
          settled = true;
        })
        .catch(() => {
          settled = true;
        });
    });

    await waitFor(() => expect(mockedApi.uploadBaxterChatAttachment).toHaveBeenCalledTimes(1));
    expect(mockedApi.uploadBaxterChatAttachment).toHaveBeenCalledWith(SCOPE, "created-1", first);
    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();
    expect(settled).toBe(false);

    await act(async () => {
      held.resolve({
        id: "att-first.log",
        name: "first.log",
        mime: "text/plain",
        size: 1,
        kind: "text",
      });
    });

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(1));
    expect(mockedApi.uploadBaxterChatAttachment).toHaveBeenCalledTimes(2);
  });

  /**
   * Weakness this kills: catching the upload failure and sending the turn with
   * the ids that did make it. The operator would see their message sent with a
   * file silently missing.
   */
  test("a failed upload rejects the whole hand-off rather than sending a thinner turn", async () => {
    const good = new File(["a"], "good.log", { type: "text/plain" });
    const bad = new File(["b"], "bad.log", { type: "text/plain" });
    mockedApi.uploadBaxterChatAttachment
      .mockImplementationOnce(async () => ({
        id: "att-good.log",
        name: "good.log",
        mime: "text/plain",
        size: 1,
        kind: "text",
      }))
      .mockImplementationOnce(async () => {
        throw new ApiError(413, "File too large");
      });

    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    await act(async () => {
      await expect(
        result.current.chat.sendInNewChat("both of these", { files: [good, bad] }),
      ).rejects.toThrow("File too large");
    });

    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();
    await waitFor(() => expect(result.current.chat.error).toBe("File too large"));
  });

  test("no files means no uploads at all", async () => {
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.messages).toHaveLength(1));

    await act(async () => {
      await result.current.chat.sendInNewChat("just words", { files: [] });
    });
    await act(async () => {
      await result.current.chat.sendInNewChat("still just words");
    });

    expect(mockedApi.uploadBaxterChatAttachment).not.toHaveBeenCalled();
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenLastCalledWith(
      SCOPE,
      expect.any(String),
      "still just words",
      "",
      [],
      undefined,
      false,
    );
  });
});

describe("the new-chat hand-off reports itself like any other send (AC9)", () => {
  test("isBusy covers the whole create → upload → POST window", async () => {
    const create = deferred<BaxterChatSnapshot>();
    const post = deferred<BaxterChatSnapshot>();
    mockedApi.createBaxterChatSession.mockImplementationOnce(() => create.promise as never);
    mockedApi.sendBaxterChatMessage.mockImplementationOnce(() => post.promise as never);

    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.isBusy).toBe(false));

    await act(async () => {
      void result.current.chat.sendInNewChat("new thread").catch(() => {});
    });
    // Busy before the session even exists: this is the window in which the
    // composer used to stay unlocked, and a second Enter made a second session.
    await waitFor(() => expect(result.current.chat.isBusy).toBe(true));

    await act(async () => {
      create.resolve(snapshot({ id: "created-1", messages: [] }));
    });
    // Still busy between the create and the POST.
    expect(result.current.chat.isBusy).toBe(true);

    await act(async () => {
      post.resolve(snapshot({ id: "created-1", messages: [{ id: "m1", role: "user", content: "new thread" }] } as never));
    });
    await waitFor(() => expect(result.current.chat.isBusy).toBe(false));
  });

  test("a failed hand-off is on chat.error, with the API's own words", async () => {
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(
      new ApiError(502, "Baxter unavailable: boom"),
    );
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.chat.error).toBeNull());

    await act(async () => {
      await expect(result.current.chat.sendInNewChat("new thread")).rejects.toThrow();
    });

    await waitFor(() => expect(result.current.chat.error).toBe("Baxter unavailable: boom"));
  });

  /**
   * Weakness this kills: `error: sendInNewChat.error?.message ?? null`. A
   * rejection with no message would then read as no failure at all, and the page
   * would render an empty alert region.
   */
  test("a failure with no message still reports the shared fallback", async () => {
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(new Error(""));
    const { result } = renderChatAt(PRIOR_ID);

    await act(async () => {
      await expect(result.current.chat.sendInNewChat("new thread")).rejects.toThrow();
    });

    await waitFor(() => expect(result.current.chat.error).toBe("Failed to send message"));
  });

  /**
   * Weakness this kills: invalidating the archive in `onSuccess` only. The
   * create may well have landed before the POST failed, so the new (empty)
   * session exists and the listing is stale — and a success-only test cannot
   * see the difference.
   */
  test("the archive is refreshed even when the hand-off fails after creating the session", async () => {
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(new ApiError(502, "boom"));
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.archive.isSuccess).toBe(true));
    const listedBefore = mockedApi.baxterChatSessions.mock.calls.length;

    await act(async () => {
      await expect(result.current.chat.sendInNewChat("new thread")).rejects.toThrow();
    });

    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(mockedApi.baxterChatSessions.mock.calls.length).toBeGreaterThan(listedBefore),
    );
  });

  test("a successful hand-off refreshes the archive too", async () => {
    const { result } = renderChatAt(PRIOR_ID);
    await waitFor(() => expect(result.current.archive.isSuccess).toBe(true));
    const listedBefore = mockedApi.baxterChatSessions.mock.calls.length;

    await act(async () => {
      await result.current.chat.sendInNewChat("new thread");
    });

    await waitFor(() =>
      expect(mockedApi.baxterChatSessions.mock.calls.length).toBeGreaterThan(listedBefore),
    );
  });

  /**
   * AC9's "one hook, not a call site". The store-backed binding and the
   * caller-held one are the same implementation, so a derivation added at a page
   * instead of here would leave this one reporting idle. The initiative thread
   * (`useInitiativeBaxterSession.ts:28`) is the caller-held shape.
   */
  test("the store-backed binding reports the same busy state as the caller-held one", async () => {
    const create = deferred<BaxterChatSnapshot>();
    mockedApi.createBaxterChatSession.mockImplementationOnce(() => create.promise as never);

    const { result } = renderHook(
      () => {
        const fromStore = useBaxterChatSession(SCOPE);
        return { fromStore };
      },
      { wrapper: Wrapper },
    );
    await waitFor(() => expect(result.current.fromStore.isBusy).toBe(false));

    await act(async () => {
      void result.current.fromStore.sendInNewChat("new thread").catch(() => {});
    });

    await waitFor(() => expect(result.current.fromStore.isBusy).toBe(true));
    await act(async () => {
      create.resolve(snapshot({ id: "created-1", messages: [] }));
    });
  });
});

/**
 * The composer's workspace picker: every path that creates a thread sends the
 * picked workspaces with the create, so none can open a thread unfocused.
 */
describe("a thread created with picked workspaces", () => {
  const PICKED = ["loregarden", "blobert"];

  function renderPicked() {
    return renderHook(
      () => {
        const [sessionId, setSessionId] = useState("");
        return useBaxterChatSessionAt("@global", sessionId, setSessionId, {
          newChatWorkspaceSlugs: PICKED,
        });
      },
      { wrapper: Wrapper },
    );
  }

  test.each([
    ["send", (chat: ReturnType<typeof useBaxterChatSessionAt>) => chat.send("hi")],
    ["sendInNewChat", (chat: ReturnType<typeof useBaxterChatSessionAt>) => chat.sendInNewChat("hi")],
    ["setRuntime", (chat: ReturnType<typeof useBaxterChatSessionAt>) => chat.setRuntime(DEFAULT_RUNTIME)],
    ["setMode", (chat: ReturnType<typeof useBaxterChatSessionAt>) => chat.setMode("research")],
  ])("%s sends them as workspace_slugs", async (_path, act_) => {
    const { result } = renderPicked();
    await act(async () => {
      await act_(result.current);
    });
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("@global", "", PICKED);
  });

  test("with none picked the create carries no focus", async () => {
    const { result } = renderChatAt("");
    await act(async () => {
      await result.current.chat.send("hi");
    });
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith(SCOPE);
  });
});
