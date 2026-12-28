/**
 * The Home hand-off: a prompt stashed on Home, consumed on `/chat`.
 *
 * Its own file rather than more of `BaxterChatPage.test.tsx`, because every
 * test here needs the same two things that file never sets up — a *prior*
 * conversation the server already holds, and a hand-off held pending.
 *
 * Why the prior conversation has to be seeded (R1): the hook clears a session
 * id the server 404s on (`useBaxterChatSession.ts:128-133`). With only
 * `baxterChatSessionId` set, the held id would be dropped before the first send
 * and the turn would land in a fresh session *without the fix* — a green test
 * proving nothing.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError, type BaxterChatSnapshot } from "../../api/client";
import { HOME_BAXTER_PROMPT_KEY, stashHomeBaxterFiles } from "../../lib/homeBaxter";
import { useUiStore } from "../../state/uiStore";
import {
  fakeChatServer,
  mockedApi,
  renderChat,
  resetBaxterChatPage,
  seedThread,
} from "./baxterChatPageHarness";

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

/**
 * The workbench's living map, which is on screen as soon as the hand-off's
 * session exists, reads the network — and jsdom has no `fetch`, so it renders
 * its own `role="alert"` reading "fetch is not defined". Two alerts make
 * `findByRole("alert")` resolve on whichever appeared first, so AC11's region
 * has to be the only one the page is reporting.
 */
jest.mock("../../api/livingMapApi", () => ({
  // A plain function, not a `jest.fn`: `resetBaxterChatPage` calls
  // `jest.resetAllMocks()`, which would strip the implementation and leave the
  // query resolving `undefined` — another error, in another alert.
  livingMapApi: {
    refresh: async () => ({ scope: "chat", scope_id: "", title: "", items: [], sources: [] }),
  },
}));

const PRIOR_ID = "prior-thread";
const PRIOR_TITLE = "Yesterday's triage";
const PRIOR_LAST = "I filed it as lg-prior-1.";
const HOME_PROMPT = "What should I look at first this morning?";

/** A promise a test settles itself, for holding one leg of the hand-off open. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/**
 * The scope as the operator left it: one conversation with turns in it, bound
 * as the open thread, and a Home prompt waiting to be consumed.
 */
function leaveAConversationOpen(reply = "Start with the stuck ticket.") {
  const threads = fakeChatServer(reply);
  const prior = seedThread(threads, {
    id: PRIOR_ID,
    title: PRIOR_TITLE,
    messages: [
      { id: "p1", role: "user", content: "Anything blocked?" },
      { id: "p2", role: "assistant", content: PRIOR_LAST },
    ],
    created_at: "2026-12-03T09:00:00.000Z",
    updated_at: "2026-12-03T09:05:00.000Z",
  } as never);
  useUiStore.setState({ baxterChatSessionId: PRIOR_ID });
  sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, HOME_PROMPT);
  return { threads, prior };
}

/** The id the hand-off's own `createBaxterChatSession` returned. */
async function createdSessionId(callIndex = 0): Promise<string> {
  const result = mockedApi.createBaxterChatSession.mock.results[callIndex];
  if (!result) {
    throw new Error(
      `createBaxterChatSession was not called ${callIndex + 1} time(s): the hand-off did not create a session of its own`,
    );
  }
  const created = (await result.value) as BaxterChatSnapshot;
  return created.id;
}

/** The ids every POST in this test was aimed at, in order. */
function postedSessionIds(): string[] {
  return mockedApi.sendBaxterChatMessage.mock.calls.map((call) => call[1] as string);
}

async function openArchive() {
  act(() => useUiStore.getState().setBaxterHistoryOpen(true));
  return screen.findByRole("complementary", { name: "Chat history" });
}

/**
 * The thread composer's send control.
 *
 * Icon-only in the dock, so its accessible name is the state it is in: "Send"
 * when idle, "Sending…" while a turn is in flight. Asked for by name, this
 * assertion would pass or fail on which state the window happens to be in.
 */
function sendControl(): HTMLButtonElement {
  const dock = document.querySelector(".baxter-chat-dock");
  if (!dock) throw new Error("the thread's composer is not rendered");
  return dock.querySelector<HTMLButtonElement>(".lg-chat-composer-send")!;
}

/** The archive rows in the order the drawer draws them. */
function archiveTitles(archive: HTMLElement): string[] {
  return [...archive.querySelectorAll(".baxter-history-row strong")].map(
    (node) => node.textContent ?? "",
  );
}

beforeEach(() => {
  resetBaxterChatPage();
});

describe("a Home send starts its own chat (AC1, AC2)", () => {
  it("posts the first turn to a session created during the hand-off, not the thread left open", async () => {
    leaveAConversationOpen();

    renderChat();

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("loregarden");
    const created = await createdSessionId();
    expect(created).not.toBe(PRIOR_ID);
    expect(postedSessionIds()).toEqual([created]);
    // The held id was a real thread the whole time, so the fix is what moved
    // the turn — not the 404 reset.
    expect(mockedApi.baxterChatSession).toHaveBeenCalledWith("loregarden", PRIOR_ID);
  });

  it("leaves the previous conversation's turns, title and place in the archive alone", async () => {
    const { threads } = leaveAConversationOpen();

    renderChat();
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId();
    await waitFor(() => expect(threads.get(created)?.messages).toHaveLength(2));

    const prior = threads.get(PRIOR_ID);
    expect(prior).toBeDefined();
    expect(prior?.messages).toHaveLength(2);
    expect(prior?.messages[prior.messages.length - 1]?.content).toBe(PRIOR_LAST);
    expect(prior?.title).toBe(PRIOR_TITLE);

    const listed = await mockedApi.baxterChatSessions("loregarden");
    expect(listed.map((entry) => entry.id).sort()).toEqual([PRIOR_ID, created].sort());
  });

  /**
   * Weakness this kills: clearing the bound id on mount instead of sending into
   * a created one. The turn would land in a new session either way, so AC1
   * passes — but the *next* ordinary send would also start a thread, because
   * nothing bound the created one.
   */
  it("binds the created session, so the next send continues it rather than starting a third", async () => {
    leaveAConversationOpen();

    renderChat();
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId();
    await waitFor(() => expect(useUiStore.getState().baxterChatSessionId).toBe(created));
    await waitFor(() => expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "And after that?" } });
    fireEvent.click(sendControl());

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(2));
    expect(postedSessionIds()).toEqual([created, created]);
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
  });
});

describe("nothing is created without a message (AC3)", () => {
  it("mounts /chat with no stashed prompt without creating a session", async () => {
    const threads = fakeChatServer();
    seedThread(threads, { id: PRIOR_ID, title: PRIOR_TITLE } as never);
    const before = (await mockedApi.baxterChatSessions("loregarden")).length;

    renderChat();
    await waitFor(() =>
      expect(screen.getByPlaceholderText("What should we ship today?")).toBeEnabled(),
    );

    expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();
    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();
    expect((await mockedApi.baxterChatSessions("loregarden")).length).toBe(before);
  });

  /** An empty stash is not a hand-off: a blank prompt must not mint a session. */
  it("treats an empty stashed prompt as no hand-off", async () => {
    fakeChatServer();
    sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, "   ");

    renderChat();
    await waitFor(() =>
      expect(screen.getByPlaceholderText("What should we ship today?")).toBeEnabled(),
    );

    expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();
  });
});

describe("resuming a past conversation still continues it (AC4)", () => {
  it("sends into the session the archive opened, not a new one", async () => {
    const threads = fakeChatServer("Still on it.");
    seedThread(threads, {
      id: PRIOR_ID,
      title: PRIOR_TITLE,
      messages: [{ id: "p1", role: "user", content: "Anything blocked?" }],
    } as never);

    renderChat();
    const archive = await openArchive();
    fireEvent.click(await within(archive).findByRole("button", { name: new RegExp(`^${PRIOR_TITLE}`) }));

    await waitFor(() => expect(useUiStore.getState().baxterChatSessionId).toBe(PRIOR_ID));
    // The hero's composer carries the same label, so wait for the thread view.
    await waitFor(() => expect(screen.getByText("Anything blocked?")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Any movement?" } });
    fireEvent.click(sendControl());

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    expect(postedSessionIds()).toEqual([PRIOR_ID]);
    expect(mockedApi.createBaxterChatSession).not.toHaveBeenCalled();
  });
});

describe("files attached on Home reach the new session (AC6)", () => {
  it("uploads them against the created id and sends their ids with the turn", async () => {
    mockedApi.uploadBaxterChatAttachment.mockImplementation(async (_slug, _id, file) => ({
      id: `att-${file.name}`,
      name: file.name,
      mime: file.type,
      size: file.size,
      kind: "text",
    }));
    const file = new File(["boom"], "trace.log", { type: "text/plain" });
    leaveAConversationOpen("Line 42.");
    stashHomeBaxterFiles([file]);

    renderChat();

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId();
    expect(mockedApi.uploadBaxterChatAttachment).toHaveBeenCalledWith("loregarden", created, file);
    expect(mockedApi.uploadBaxterChatAttachment).not.toHaveBeenCalledWith(
      "loregarden",
      PRIOR_ID,
      file,
    );
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledWith(
      "loregarden",
      created,
      HOME_PROMPT,
      "",
      ["att-trace.log"],
      undefined,
      false,
    );
  });

  /**
   * Weakness this kills: reporting the rejected upload only as a toast. The
   * operator would be left on an empty thread with no message and no reason.
   */
  it("reports a rejected upload on the page and sends nothing", async () => {
    mockedApi.uploadBaxterChatAttachment.mockRejectedValue(new ApiError(413, "File too large"));
    leaveAConversationOpen();
    stashHomeBaxterFiles([new File(["boom"], "trace.log", { type: "text/plain" })]);

    renderChat();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn't start that chat: File too large. Your message is kept.");
    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();
  });
});

describe("the chat page after a Home send answers the operator's question (AC7)", () => {
  it("shows only the turn just sent, with the previous conversation second in the archive", async () => {
    leaveAConversationOpen("Start with the stuck ticket.");

    renderChat();

    await waitFor(() => expect(screen.getByText(HOME_PROMPT)).toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByText("Start with the stuck ticket.")).toBeInTheDocument(),
    );
    // The thread is the new conversation's, so the previous one's turns are not
    // in it — that is the whole observable difference this ticket buys.
    expect(screen.queryByText(PRIOR_LAST)).not.toBeInTheDocument();
    expect(screen.queryByText("Anything blocked?")).not.toBeInTheDocument();

    const archive = await openArchive();
    await waitFor(() => expect(archiveTitles(archive).length).toBe(2));
    // Newest first: the Home send, then the conversation it did not disturb.
    expect(archiveTitles(archive)).toEqual([HOME_PROMPT, PRIOR_TITLE]);
    const priorRow = within(archive).getByRole("button", {
      name: new RegExp(`^${PRIOR_TITLE}`),
    });
    expect(priorRow).toHaveTextContent(PRIOR_LAST);

    // One click resumes it, and nothing new was added to reach it.
    fireEvent.click(priorRow);
    await waitFor(() => expect(screen.getByText(PRIOR_LAST)).toBeInTheDocument());
    expect(useUiStore.getState().baxterChatSessionId).toBe(PRIOR_ID);
  });
});

describe("loading, in flight and empty while the hand-off runs (AC10)", () => {
  it("is busy from before the session exists, with no hero, no Stop and no second session", async () => {
    const create = deferred<BaxterChatSnapshot>();
    const { threads } = leaveAConversationOpen();
    mockedApi.createBaxterChatSession.mockImplementationOnce(() => create.promise as never);

    renderChat();

    // The walker, not the welcome shell: a send is already running.
    expect(await screen.findByText("Baxter is looking…")).toBeInTheDocument();
    expect(screen.getByText("Fetching a reply from your workspace model")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Ask Baxter" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Ask Baxter")).not.toBeInTheDocument();
    // No spinner or skeleton was added for this window.
    expect(document.querySelector("[role='progressbar']")).toBeNull();

    // Send is disabled, and no Stop is offered — `stopTurn` would still name
    // the previous conversation's id in this window.
    expect(sendControl()).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();

    // A second Enter is a no-op: one `createBaxterChatSession` across the window.
    const input = screen.getByLabelText("Message");
    fireEvent.change(input, { target: { value: "and this too" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
    expect(mockedApi.sendBaxterChatMessage).not.toHaveBeenCalled();
    expect(mockedApi.stopBaxterChatTurn).not.toHaveBeenCalled();

    await act(async () => {
      create.resolve(
        seedThread(threads, {
          id: "created-held",
          title: "New chat",
          messages: [],
          updated_at: "2026-12-04T10:00:00.000Z",
        } as never),
      );
    });
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    expect(postedSessionIds()).toEqual(["created-held"]);
  });

  /**
   * The second half of the same window. Weakness this kills: suppressing Stop
   * only until the create resolves — there is still no run to stop until the
   * POST lands, and `sessionId` is the created (empty) thread by then.
   */
  it("offers no Stop between the create and the POST either", async () => {
    const post = deferred<BaxterChatSnapshot>();
    leaveAConversationOpen();
    mockedApi.sendBaxterChatMessage.mockImplementationOnce(() => post.promise as never);

    renderChat();

    expect(await screen.findByText("Baxter is looking…")).toBeInTheDocument();
    await waitFor(() => expect(mockedApi.createBaxterChatSession).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    expect(sendControl()).toBeDisabled();

    const created = await createdSessionId();
    await act(async () => {
      post.resolve({
        ...(await mockedApi.baxterChatSession("loregarden", created)),
        messages: [
          { id: "m1", role: "user", content: HOME_PROMPT },
          { id: "m2", role: "assistant", content: "Start with the stuck ticket." },
        ],
      } as never);
    });
    await waitFor(() => expect(screen.getByText(HOME_PROMPT)).toBeInTheDocument());
    expect(mockedApi.stopBaxterChatTurn).not.toHaveBeenCalled();
  });

  /** Stop comes back for an ordinary turn on the hand-off's own session. */
  it("offers Stop again once the hand-off's session is the one a turn is running in", async () => {
    const follow = deferred<BaxterChatSnapshot>();
    leaveAConversationOpen();

    renderChat();
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId();
    await waitFor(() => expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument());

    mockedApi.sendBaxterChatMessage.mockImplementationOnce(() => follow.promise as never);
    fireEvent.change(screen.getByLabelText("Message"), { target: { value: "And after that?" } });
    fireEvent.click(sendControl());

    const stop = await screen.findByRole("button", { name: "Stop" });
    fireEvent.click(stop);
    await waitFor(() => expect(mockedApi.stopBaxterChatTurn).toHaveBeenCalledWith("loregarden", created));

    await act(async () => {
      follow.resolve(await mockedApi.baxterChatSession("loregarden", created));
    });
  });

  /**
   * `/queue` is pinned unchanged by AC10, and the hand-off is where it is most
   * easily broken: `composerQueueKey` is built from `chat.sessionId`, which the
   * hand-off changes mid-flight, so a follow-up queued against the previous
   * conversation's key would never drain.
   */
  it("holds a /queue follow-up through the hand-off and drains it into the new session", async () => {
    const post = deferred<BaxterChatSnapshot>();
    leaveAConversationOpen();
    mockedApi.sendBaxterChatMessage.mockImplementationOnce(() => post.promise as never);

    renderChat();
    expect(await screen.findByText("Baxter is looking…")).toBeInTheDocument();

    const input = screen.getByLabelText("Message");
    fireEvent.change(input, { target: { value: "/queue and then the blocked one" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(1);

    const created = await createdSessionId();
    await act(async () => {
      post.resolve({
        ...(await mockedApi.baxterChatSession("loregarden", created)),
        messages: [{ id: "m1", role: "user", content: HOME_PROMPT }],
      } as never);
    });

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(2));
    expect(postedSessionIds()).toEqual([created, created]);
    expect(mockedApi.sendBaxterChatMessage.mock.calls[1]?.[2]).toBe("and then the blocked one");
  });
});

describe("a failed hand-off is reported, kept and retried once (AC11)", () => {
  async function failTheHandOff(error: Error) {
    leaveAConversationOpen();
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(error);
    renderChat();
    const alert = await screen.findByRole("alert");
    return alert;
  }

  it("says what failed, in those words, and offers Retry and Discard", async () => {
    const alert = await failTheHandOff(new ApiError(502, "Baxter unavailable: boom"));

    expect(alert).toHaveTextContent(
      "Couldn't start that chat: Baxter unavailable: boom. Your message is kept.",
    );
    expect(within(alert).getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(within(alert).getByRole("button", { name: "Discard" })).toBeInTheDocument();
    // Never re-stashed: the bootstrap effect reads the stash on mount and would
    // re-send, unattended, a message the operator never retried.
    expect(sessionStorage.getItem(HOME_BAXTER_PROMPT_KEY)).toBeNull();
  });

  /** The hook's fallback, for a failure that carries no message of its own. */
  it("falls back to the hook's wording when the failure has none", async () => {
    const alert = await failTheHandOff(new Error(""));

    expect(alert).toHaveTextContent(
      "Couldn't start that chat: Failed to send message. Your message is kept.",
    );
  });

  /**
   * R3, the one that makes this more than a message. `sendInNewChat` binds the
   * created id before the POST, so the empty session already exists: a Retry
   * that creates again leaves two.
   */
  it("retries into the session already created, leaving at most one behind", async () => {
    const alert = await failTheHandOff(new ApiError(502, "Baxter unavailable: boom"));
    const created = await createdSessionId();

    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(2));
    // The kept copy is re-used verbatim; nothing is retyped.
    expect(mockedApi.sendBaxterChatMessage.mock.calls[1]?.[2]).toBe(HOME_PROMPT);
    expect(postedSessionIds()).toEqual([created, created]);
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("retries the kept attachments too, not only the text", async () => {
    mockedApi.uploadBaxterChatAttachment.mockImplementation(async (_slug, _id, file) => ({
      id: `att-${file.name}`,
      name: file.name,
      mime: file.type,
      size: file.size,
      kind: "text",
    }));
    const file = new File(["boom"], "trace.log", { type: "text/plain" });
    leaveAConversationOpen();
    stashHomeBaxterFiles([file]);
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(new ApiError(502, "boom"));

    renderChat();
    const alert = await screen.findByRole("alert");
    const created = await createdSessionId();
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(2));
    expect(mockedApi.sendBaxterChatMessage.mock.calls[1]).toEqual([
      "loregarden",
      created,
      HOME_PROMPT,
      "",
      ["att-trace.log"],
      undefined,
      false,
    ]);
  });

  /**
   * The other branch of the routing rule: the create itself failed, so there is
   * no session to send into and the retry has to start one.
   */
  it("starts a new chat on retry when the create is what failed", async () => {
    leaveAConversationOpen();
    mockedApi.createBaxterChatSession.mockRejectedValueOnce(new ApiError(500, "Create failed"));

    renderChat();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Couldn't start that chat: Create failed. Your message is kept.");
    expect(useUiStore.getState().baxterChatSessionId).toBe(PRIOR_ID);

    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId(1);
    expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(2);
    // Still not the thread the operator left, even on the retry.
    expect(postedSessionIds()).toEqual([created]);
  });

  it("holds Retry while a retry is in flight, so one click cannot become two", async () => {
    const retry = deferred<BaxterChatSnapshot>();
    const alert = await failTheHandOff(new ApiError(502, "boom"));
    mockedApi.sendBaxterChatMessage.mockImplementationOnce(() => retry.promise as never);

    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Retry" })).toBeDisabled(),
    );
    const created = await createdSessionId();
    await act(async () => {
      retry.resolve(await mockedApi.baxterChatSession("loregarden", created));
    });
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(2);
  });

  it("drops the kept copy and the region on Discard", async () => {
    const alert = await failTheHandOff(new ApiError(502, "boom"));

    fireEvent.click(within(alert).getByRole("button", { name: "Discard" }));

    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalledTimes(1);
  });

  /**
   * Weakness this kills: turning *every* failure on this page into the Retry
   * region. An ordinary send keeps its draft in the composer already, so a
   * second copy of it behind a Retry button would be two places to resend from.
   */
  it("leaves an ordinary send's failure as the plain line, with no buttons", async () => {
    fakeChatServer();
    mockedApi.sendBaxterChatMessage.mockRejectedValue(new ApiError(502, "Baxter unavailable: boom"));

    renderChat();
    await waitFor(() =>
      expect(screen.getByPlaceholderText("What should we ship today?")).toBeEnabled(),
    );
    fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
      target: { value: "Hello" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Ask Baxter/i }));

    await waitFor(() =>
      expect(screen.getByText("Baxter unavailable: boom")).toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Discard" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Your message is kept/)).not.toBeInTheDocument();
  });
});

describe("keyboard and focus (AC12)", () => {
  it("moves no focus on arrival, and announces the failure once", async () => {
    leaveAConversationOpen();
    mockedApi.sendBaxterChatMessage.mockRejectedValueOnce(new ApiError(502, "boom"));

    const { container } = renderChat();
    // Arriving at /chat steals focus from nothing: the hand-off is already
    // running, and a composer grabbing focus would scroll the reply away.
    expect(document.activeElement).toBe(document.body);

    const alert = await screen.findByRole("alert");
    const thread = container.querySelector("[aria-live='polite']");
    expect(thread).not.toBeNull();
    // Inside the polite region the alert would be announced twice.
    expect(thread).not.toContainElement(alert);
  });

  it("keeps every archive entry a button, with aria-current on the open conversation", async () => {
    leaveAConversationOpen();

    renderChat();
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    const created = await createdSessionId();
    const archive = await openArchive();
    await waitFor(() => expect(archiveTitles(archive).length).toBe(2));

    const rows = [...archive.querySelectorAll(".baxter-history-entry")];
    expect(rows.length).toBeGreaterThanOrEqual(2);
    for (const row of rows) expect(row.tagName).toBe("BUTTON");
    const current = archive.querySelectorAll("[aria-current='true']");
    expect(current).toHaveLength(1);
    expect(current[0]).toHaveTextContent(HOME_PROMPT);
    expect(useUiStore.getState().baxterChatSessionId).toBe(created);
  });

  it("closes the command palette on Escape without leaving the page", async () => {
    leaveAConversationOpen();

    renderChat();
    await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByText("Baxter is looking…")).not.toBeInTheDocument());

    const input = screen.getByLabelText("Message");
    fireEvent.change(input, { target: { value: "/" } });
    // Found in the DOM rather than by role: the panel is `visibility: hidden`
    // until it has been measured, which makes it and its options inaccessible
    // to a role query in jsdom.
    await waitFor(() => expect(document.querySelector(".lg-composer-menu")).not.toBeNull());

    fireEvent.keyDown(input, { key: "Escape" });

    await waitFor(() => expect(document.querySelector(".lg-composer-menu")).toBeNull());
    expect(screen.getByLabelText("Message")).toBeInTheDocument();
  });
});
