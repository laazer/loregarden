import { replaceEqualDeep, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo } from "react";

import { ApiError, api, type Approval, type BaxterChatSnapshot, type WorkspaceRuntimeSettings } from "../api/client";
import type { BaxterChatThreadMode } from "../api/chatTypes";
import { baxterChatApi } from "../api/baxterChatApi";
import type { ChatSession } from "../lib/chatSession";
import { isRunStatusBusy } from "../lib/chatSession";
import { DEFAULT_RUNTIME } from "../lib/runtimeSettings";
import { useUiStore } from "../state/uiStore";
import { unpublishedCommitsRefusal, type ChatDeleteOutcome } from "../lib/chatDeleteRefusal";
import { mergeChatSnapshot, prependEarlierPage } from "../lib/chatHistoryWindow";

export interface BaxterChatSessionBinding extends ChatSession {
  /** The open thread's server id, or "" before the first message creates one. */
  sessionId: string;
  title: string;
  snapshot: BaxterChatSnapshot | undefined;
  /** In-flight Home-chat approvals for this thread (also listed on the board). */
  pendingApprovals: Approval[];
  openSession: (id: string) => void;
  startNewChat: () => void;
  /**
   * Create a fresh thread and send into it, in that order — with the files the
   * turn carries, which are uploaded against the created thread, never the one
   * the caller happened to have open.
   */
  sendInNewChat: (content: string, options?: { files?: File[] }) => Promise<unknown>;
  /**
   * Branch the open thread: copy settled history into a new session, switch to
   * it, and optionally send `body` as the first new turn.
   */
  forkSession: (body?: string) => Promise<unknown>;
  /**
   * Branch from one turn: copy history up to and including `messageId` and
   * switch to the branch. Everything after that turn is left behind, which is
   * the point — this is "try again from here".
   */
  forkFromMessage: (messageId: string) => Promise<unknown>;
  renameSession: (id: string, title: string) => Promise<unknown>;
  /**
   * Delete a thread. Resolves `{ deleted: false, unpublished }` instead of
   * deleting when its branch holds commits nothing else does, so the caller can
   * ask; pass `confirmUnpublished` with the operator's yes.
   */
  deleteSession: (id: string, options?: { confirmUnpublished?: boolean }) => Promise<ChatDeleteOutcome>;
  /** Stop the in-flight turn and unlock the composer. */
  stop: () => Promise<unknown>;
  isStopping: boolean;
  runtime: WorkspaceRuntimeSettings;
  setRuntime: (runtime: WorkspaceRuntimeSettings) => Promise<void>;
  isSavingRuntime: boolean;
  /** General or research; a research thread reads and records, and never edits code. */
  mode: BaxterChatThreadMode;
  setMode: (mode: BaxterChatThreadMode) => Promise<unknown>;
  isSettingMode: boolean;
}

/**
 * Every write of a thread's snapshot goes through this, polls and mutation
 * responses alike, so the older pages only the cache holds survive it. Then the
 * usual structural sharing, so unchanged messages keep their identity.
 */
function keepEarlierPages(prev: unknown, next: unknown): unknown {
  return replaceEqualDeep(
    prev,
    mergeChatSnapshot(prev as BaxterChatSnapshot | undefined, next as BaxterChatSnapshot),
  );
}

/** What one turn carries: its text, an optional skill, its files, and what it answers. */
interface TurnRequest {
  content: string;
  skill?: string;
  files?: File[];
  answersQuestion?: string;
  queueIfBusy?: boolean;
}

/**
 * One turn into `sessionId`: its files uploaded first, then the message.
 *
 * Module level and shared by both send paths, so neither can drift from the
 * other about which thread a file is filed under. Uploaded one at a time and
 * before the turn: the turn names files by id, and a failed upload rejects the
 * whole send rather than quietly sending a thinner one.
 */
async function postTurn(
  scope: string,
  sessionId: string,
  { content, skill = "", files = [], answersQuestion, queueIfBusy = false }: TurnRequest,
) {
  const attachmentIds: string[] = [];
  for (const file of files) {
    const stored = await api.uploadBaxterChatAttachment(scope, sessionId, file);
    attachmentIds.push(stored.id);
  }
  return api.sendBaxterChatMessage(scope, sessionId, content, skill, attachmentIds, answersQuestion, queueIfBusy);
}

/** What one fork asks for: where to cut, and an optional first turn on the branch. */
interface ForkRequest {
  body?: string;
  throughMessageId?: string;
}

/** Keyed by chat scope (`lib/chatScope`): each scope is its own archive. */
const NO_SLUGS: readonly string[] = [];

export function baxterChatSessionsKey(scope: string) {
  return ["baxter-chat-sessions", scope] as const;
}

export function baxterChatSessionKey(scope: string, sessionId: string) {
  return ["baxter-chat-session", scope, sessionId] as const;
}

/**
 * The Home Baxter conversation as a `ChatSession`.
 *
 * The thread is server-owned: messages, the busy flag, and the reply all come
 * from the snapshot rather than from the send promise, so a reload or a dropped
 * connection costs the response and not the answer.
 *
 * A thread is created lazily on the first send. Opening Home would otherwise
 * mint an empty row in the archive every time, and an archive full of blank
 * conversations is worse than none.
 */
/**
 * The Home conversation, on the session id the app-wide store holds.
 *
 * The store is a single id, which is right for the pages: Home and the chat
 * page are two views of *the* conversation, and opening a thread in one should
 * open it in the other. It is wrong for anything that wants a conversation of
 * its own — two chat panes in a view would share one thread, and each would
 * switch the other's. Those callers use `useBaxterChatSessionAt` and hold the
 * id themselves.
 */
export function useBaxterChatSession(
  scope: string,
  options: BaxterChatSessionOptions = {},
): BaxterChatSessionBinding {
  const sessionId = useUiStore((s) => s.baxterChatSessionId);
  const setSessionId = useUiStore((s) => s.setBaxterChatSessionId);
  return useBaxterChatSessionAt(scope, sessionId, setSessionId, options);
}

export interface BaxterChatSessionOptions {
  /**
   * Workspaces a thread this hook creates is focused on, sent as
   * `workspace_slugs` with the create (the composer's workspace picker).
   * Empty creates the archive's plain thread.
   */
  newChatWorkspaceSlugs?: readonly string[];
}

/**
 * The same conversation, with the caller deciding which one it is.
 *
 * Split out rather than adding an optional argument, because the store read is
 * a *hook* — an optional parameter would still call it, and a container
 * primitive may not touch `state/` at all: a zustand read outside a provider
 * returns a value instead of throwing, so the coupling would be invisible.
 * Everything below this line was already written in terms of `sessionId` and
 * `setSessionId`; only where they come from has changed.
 */
export function useBaxterChatSessionAt(
  scope: string,
  sessionId: string,
  setSessionId: (id: string) => void,
  { newChatWorkspaceSlugs = NO_SLUGS }: BaxterChatSessionOptions = {},
): BaxterChatSessionBinding {
  const qc = useQueryClient();
  // Every create goes through here, so no path can open a thread without the
  // workspaces the operator picked for it.
  const createThread = () =>
    newChatWorkspaceSlugs.length
      ? api.createBaxterChatSession(scope, "", [...newChatWorkspaceSlugs])
      : api.createBaxterChatSession(scope);

  const enabled = Boolean(scope && sessionId);
  const queryKey = useMemo(
    () => baxterChatSessionKey(scope, sessionId),
    [scope, sessionId],
  );

  const snapshot = useQuery({
    queryKey,
    queryFn: () => api.baxterChatSession(scope, sessionId),
    enabled,
    // Poll fast while a turn is in flight or waiting on the operator.
    refetchInterval: (query) => {
      const data = query.state.data;
      if (!data) return 10_000;
      if (data.run_status !== "idle") return 1500;
      if ((data.pending_approvals?.length ?? 0) > 0) return 2000;
      return 10_000;
    },
    retry: false,
    structuralSharing: keepEarlierPages,
  });

  // A thread deleted elsewhere (or a stale id from a previous database) must not
  // leave Home stuck on a conversation the server does not have.
  useEffect(() => {
    if (snapshot.error instanceof ApiError && snapshot.error.status === 404) {
      setSessionId("");
    }
  }, [snapshot.error, setSessionId]);

  const invalidateArchive = useCallback(() => {
    qc.invalidateQueries({ queryKey: baxterChatSessionsKey(scope) });
  }, [qc, scope]);

  const sendMessage = useMutation({
    meta: { errorTitle: "Send message" },
    mutationFn: async (turn: TurnRequest) => {
      let id = sessionId;
      if (!id) {
        const created = await createThread();
        id = created.id;
        setSessionId(id);
      }
      return postTurn(scope, id, turn);
    },
    onSuccess: (result) => {
      // The POST returns the thread with the user turn already on it, so the
      // message appears without waiting a poll interval.
      qc.setQueryData(baxterChatSessionKey(scope, result.id), result);
      invalidateArchive();
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["baxter-chat-session", scope] });
    },
  });

  // A note's "Send in new chat" cannot be `startNewChat()` followed by `send()`:
  // the id this hook closes over is still the old thread's for the rest of the
  // tick, so the message would land in the conversation the operator just left.
  // Creating the thread first makes the target explicit.
  const sendInNewChat = useMutation({
    meta: { errorTitle: "Send message" },
    mutationFn: async ({ content, files }: { content: string; files?: File[] }) => {
      const created = await createThread();
      setSessionId(created.id);
      return postTurn(scope, created.id, { content, files });
    },
    onSuccess: (result) => {
      qc.setQueryData(baxterChatSessionKey(scope, result.id), result);
      invalidateArchive();
    },
    onSettled: () => {
      // On the failing path too: the create may well have landed before the
      // POST did not, so the archive holds a thread the listing has not seen.
      // Only the archive — the thread itself came back on the POST, and
      // re-reading it here would overwrite that with a snapshot taken before
      // the turn landed.
      invalidateArchive();
    },
  });

  const forkSession = useMutation({
    meta: { errorTitle: "Fork chat" },
    mutationFn: async ({ body = "", throughMessageId = "" }: ForkRequest = {}) => {
      if (!sessionId) throw new Error("No chat session to fork");
      const forked = await baxterChatApi.forkSession(
        scope,
        sessionId,
        throughMessageId,
      );
      setSessionId(forked.id);
      qc.setQueryData(baxterChatSessionKey(scope, forked.id), forked);
      invalidateArchive();
      const text = body.trim();
      if (!text) return forked;
      return api.sendBaxterChatMessage(scope, forked.id, text);
    },
    onSuccess: (result) => {
      qc.setQueryData(baxterChatSessionKey(scope, result.id), result);
      invalidateArchive();
    },
  });

  const renameSession = useMutation({
    meta: { errorTitle: "Rename session" },
    mutationFn: ({ id, title }: { id: string; title: string }) =>
      api.renameBaxterChatSession(scope, id, title),
    onSuccess: (result) => {
      qc.setQueryData(baxterChatSessionKey(scope, result.id), result);
      invalidateArchive();
    },
  });

  const deleteSession = useMutation({
    meta: { errorTitle: "Delete session" },
    mutationFn: async ({ id, confirmUnpublished = false }: { id: string; confirmUnpublished?: boolean }) => {
      try {
        await api.deleteBaxterChatSession(scope, id, confirmUnpublished);
        return { deleted: true } as const;
      } catch (error) {
        // The one refusal that is a question for the operator, not a failure:
        // answered rather than thrown, so it never reaches the error toast.
        const unpublished = unpublishedCommitsRefusal(error);
        if (unpublished) return { deleted: false, unpublished } as const;
        throw error;
      }
    },
    onSuccess: (result, { id }) => {
      if (!result.deleted) return;
      if (id === sessionId) setSessionId("");
      invalidateArchive();
    },
  });

  const loadEarlier = useMutation({
    meta: { errorTitle: "Load earlier messages" },
    mutationFn: async () => {
      const before = qc.getQueryData<BaxterChatSnapshot>(queryKey)?.messages[0]?.id;
      if (!before) throw new Error("No loaded messages to page back from");
      return { before, page: await api.baxterChatMessagesBefore(scope, sessionId, before) };
    },
    onSuccess: ({ before, page }) => {
      qc.setQueryData<BaxterChatSnapshot>(queryKey, (current) =>
        prependEarlierPage(current, before, page),
      );
    },
  });

  const stopTurn = useMutation({
    meta: { errorTitle: "Stop turn" },
    mutationFn: async () => {
      if (!sessionId) throw new Error("No chat session");
      return api.stopBaxterChatTurn(scope, sessionId);
    },
    onSuccess: (result) => {
      qc.setQueryData(baxterChatSessionKey(scope, result.id), result);
      invalidateArchive();
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["baxter-chat-session", scope] });
    },
  });

  const saveRuntime = useMutation({
    meta: { errorTitle: "Save chat runtime" },
    mutationFn: async (runtime: WorkspaceRuntimeSettings) => {
      let id = sessionId;
      if (!id) {
        const created = await createThread();
        id = created.id;
        setSessionId(id);
        qc.setQueryData(baxterChatSessionKey(scope, id), created);
        invalidateArchive();
      }
      return api.setBaxterChatRuntime(scope, id, runtime);
    },
    onSuccess: (runtime, _variables) => {
      const id = sessionId || useUiStore.getState().baxterChatSessionId;
      if (id) {
        qc.setQueryData<BaxterChatSnapshot>(
          baxterChatSessionKey(scope, id),
          (current) => (current ? { ...current, runtime } : current),
        );
      }
      invalidateArchive();
    },
  });

  const saveMode = useMutation({
    meta: { errorTitle: "Switch chat mode" },
    mutationFn: async (mode: BaxterChatThreadMode) => {
      let id = sessionId;
      if (!id) {
        const created = await createThread();
        id = created.id;
        setSessionId(id);
        invalidateArchive();
      }
      return api.setBaxterChatMode(scope, id, mode);
    },
    onSuccess: (updated) => {
      qc.setQueryData(baxterChatSessionKey(scope, updated.id), updated);
    },
  });

  // The two spellings of "send a turn", so the newer one's outcome is the
  // thread's: a retry that succeeds through `send` must not go on reporting the
  // hand-off's failure, and a hand-off must not go on reporting an earlier
  // send's. React Query keeps a failed mutation's error until that same
  // mutation runs again, which is never on the path that recovered.
  const latestSend =
    sendInNewChat.submittedAt > sendMessage.submittedAt ? sendInNewChat : sendMessage;

  // Home chat publishes the capability matrix rather than the resolved intent,
  // so read the same two flags `resolve_chat_intent` reads. Unknown counts as
  // capable: a first paint that warned "advisory" and then took it back on load
  // would be worse than silence.
  const capabilities = snapshot.data?.adapter_capabilities;
  const canAct = !capabilities || capabilities.permission_bridge || capabilities.plan_execute;

  return {
    kind: "baxter-home",
    id: sessionId,
    sessionId,
    title: snapshot.data?.title ?? "",
    messages: snapshot.data?.messages ?? [],
    pendingApprovals: snapshot.data?.pending_approvals ?? [],
    // The in-flight POST covers the gap before the first poll reports
    // "running"; the new-chat hand-off needs it from before its thread even
    // exists, or the composer sits unlocked beside an empty thread and a second
    // Enter starts a second session.
    isBusy:
      isRunStatusBusy(snapshot.data?.run_status) ||
      sendMessage.isPending ||
      sendInNewChat.isPending,
    isSending: sendMessage.isPending || sendInNewChat.isPending,
    runStatus: snapshot.data?.run_status,
    wait: snapshot.data?.wait ?? null,
    activeTurnId: snapshot.data?.active_turn_id ?? null,
    canAct,
    chatMode: snapshot.data?.chat_mode,
    isLoading: enabled && snapshot.isLoading,
    // A missing thread is recovered from above, so it is not a load failure.
    loadError:
      snapshot.isError && !(snapshot.error instanceof ApiError && snapshot.error.status === 404),
    error: latestSend.isError
      ? (latestSend.error as Error)?.message || "Failed to send message"
      : saveRuntime.isError
        ? (saveRuntime.error as Error)?.message || "Failed to save model settings"
      : null,
    send: (content: string, options) =>
      sendMessage.mutateAsync({
        content,
        skill: options?.skill,
        files: options?.files,
        answersQuestion: options?.answersQuestion,
        queueIfBusy: options?.queueIfBusy,
      }),
    queuesWhileBusy: true,
    sendInNewChat: (content: string, options) =>
      sendInNewChat.mutateAsync({ content, files: options?.files }),
    forkSession: (body = "") => forkSession.mutateAsync({ body }),
    forkFromMessage: (messageId: string) =>
      forkSession.mutateAsync({ throughMessageId: messageId }),
    stop: () => stopTurn.mutateAsync(),
    isStopping: stopTurn.isPending,
    snapshot: snapshot.data,
    openSession: setSessionId,
    startNewChat: () => setSessionId(""),
    renameSession: (id: string, title: string) => renameSession.mutateAsync({ id, title }),
    deleteSession: (id: string, options?: { confirmUnpublished?: boolean }) =>
      deleteSession.mutateAsync({ id, confirmUnpublished: options?.confirmUnpublished }),
    runtime: snapshot.data?.runtime ?? DEFAULT_RUNTIME,
    setRuntime: async (runtime) => {
      await saveRuntime.mutateAsync(runtime);
    },
    isSavingRuntime: saveRuntime.isPending,
    mode: snapshot.data?.mode ?? "general",
    setMode: (mode) => saveMode.mutateAsync(mode),
    isSettingMode: saveMode.isPending,
    earlierHistory: snapshot.data?.earlier_count
      ? {
          count: snapshot.data.earlier_count,
          loading: loadEarlier.isPending,
          load: () => loadEarlier.mutate(),
        }
      : undefined,
  };
}
