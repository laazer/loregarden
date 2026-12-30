import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { api, type Approval, type TicketSummary } from "../api/client";
import { BaxterHero, BaxterWelcomeIntro } from "../components/chat/BaxterWelcome";
import { ChatComposerMenu } from "../components/chat/ChatComposerMenu";
import { ChatHistorySidebar } from "../components/chat/ChatHistorySidebar";
import { ChatPanelControls } from "../components/chat/ChatPanelControls";
import { ChatPromptRow } from "../components/chat/ChatPromptRow";
import { ChatScopeNote } from "../components/chat/ChatScopeNote";
import { ChatWorkspacePicker } from "../components/chat/ChatWorkspacePicker";
import { ChatSideCard } from "../components/chat/ChatSideCard";
import { useUnpublishedChatDelete } from "../components/chat/UnpublishedChatDeleteDialog";
import {
  ComposerAttachmentTray,
  MessageAttachments,
} from "../components/chat/ComposerAttachments";
import { primitiveGallerySections } from "../components/chat/primitiveGallery";
import { PendingApprovalsSection } from "../components/PendingApprovalsSection";
import { navigateToReview } from "../lib/useAppNavigation";
import { Button } from "../components/ui/Button";
import { LoadFailed } from "../components/garden/GardenState";
import { ChatWaitCard } from "../components/chat/ChatWaitCard";
import { StudioChatComposer, StudioChatMessages } from "../components/studio/StudioChat";
import { useApprovalResolution } from "../hooks/useApprovalResolution";
import type { ChatArchive } from "../hooks/useActiveChatSession";
import { useChatSessionUrl } from "../hooks/useChatSessionUrl";
import { useBaxterChatSession, type BaxterChatSessionBinding } from "../hooks/useBaxterChatSession";
import {
  composerQueueKey,
  useComposerCommands,
  type UseComposerCommandsOptions,
} from "../hooks/useComposerCommands";
import { useComposerAttachments } from "../hooks/useComposerAttachments";
import { useComposerHostActions } from "../hooks/useComposerHostActions";
import { useChatWorkbench } from "../hooks/useChatWorkbench";
import { useChatWorkbenchState } from "../hooks/useChatWorkbenchActions";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { useChatMessageActions } from "../hooks/useChatMessageActions";
import { chatScopeLabel, useChatScope, type ChatScopeState } from "../hooks/useChatScope";
import { useNewChatWorkspaces, type NewChatWorkspaces } from "../hooks/useNewChatWorkspaces";
import { sameSelection } from "../lib/chatWorkspaces";
import { chatScopeInitiativeId, chatScopeWorkspaceSlug, isGlobalChatScope } from "../lib/chatScope";
import {
  FILES_CANNOT_QUEUE,
  canSendMessage,
  isTurnInFlight,
  sendCardAnswer,
  showsChatWalker,
} from "../lib/chatSession";
import { TRIAGE_AGENT_NAME } from "../lib/triageAgent";
import {
  BAXTER_RESEARCH,
  INITIATIVE_TRIAGE,
  TRY_ASKING,
  withReplyPrompts,
} from "../lib/dockChatPrompts";
import {
  takeHomeBaxterFiles,
  takeHomeBaxterPrompt,
  takeHomeBaxterWorkspaces,
} from "../lib/homeBaxter";
import { useComposerQueueStore } from "../state/composerQueueStore";
import { useUiStore } from "../state/uiStore";
import { showChatMessage } from "../lib/chatJump";
import { formatApprovalResolveError } from "../utils/approvalErrors";
import { useScrollbarGutterVar } from "../hooks/useScrollbarGutterVar";
import "./BaxterChatPage.css";
import "./BaxterChatGarden.css";

/**
 * Everything a composer needs for `/` and `@` except its own draft.
 *
 * The two composers on this page own their drafts locally so typing does not
 * re-render the thread; the rest is the page's, and identical for both.
 */
type ComposerHostOptions = Omit<UseComposerCommandsOptions, "value" | "onChange">;

/** Sends a turn: the draft's text and whatever files are attached to it. */
type ComposerSend = (text: string, files: File[]) => void;

/**
 * The Home hand-off's failure, kept on the page.
 *
 * `content` and `files` are what a Retry re-sends, so nothing is retyped. They
 * live here and are never re-stashed into sessionStorage: the bootstrap effect
 * reads the stash on mount, so a re-stashed message would be sent again,
 * unattended, on the next one. The cost is that navigating away from `/chat`
 * loses them, which is the trade this ticket chose.
 *
 * `leftSessionId` is the thread the hand-off left. It is what lets a Retry tell
 * a failed POST (the hook bound the session it created, so the open id moved)
 * from a failed create (it did not), and so leave at most one session behind.
 * `chat.sessionId` alone cannot: a failed create leaves the previous
 * conversation's id in place.
 *
 * `dismissed` keeps the page owning `chat.error` after Discard, so a failure the
 * operator has already waved off does not come back as the plain error line.
 * The next ordinary send hands that ownership back.
 */
type KeptHandOff = {
  content: string;
  files: File[];
  leftSessionId: string;
  dismissed: boolean;
};

type ChatRole = "user" | "assistant";

type ChatTurn = {
  id: string;
  role: ChatRole;
  text: string;
  parts?: import("../components/chat/primitives/types").ChatPart[];
  suggestions?: string[];
};

/** Always offered: the question the workbench exists to make one click. */
const MOST_VALUABLE_TICKET = "Find the most valuable ticket";

/** Openers for a new chat. The composer's placeholder already asks "what should we ship". */
const EMPTY_CHIPS = [
  MOST_VALUABLE_TICKET,
  "What should I look at first?",
  "Review what's waiting on me",
  "Triage the stuck tickets",
] as const;

/** A new research thread says what it is for; the workspace's ticket counts are not its subject. */
const RESEARCH_SUMMARY =
  "Research thread: ask which projects do something. Baxter checks each claim in the project's source and records what it finds.";

/** As many as one line under the composer holds at the reading width. */
const PROMPT_LIMIT = 4;

function pendingApprovals(approvals: Approval[] | undefined): Approval[] {
  return (approvals ?? []).filter((a) => !a.status || a.status === "pending");
}

function suggestionChips(approvals: Approval[], tickets: TicketSummary[]): string[] {
  const blocked = tickets.filter((t) => t.state === "blocked");
  if (approvals.length) {
    return [
      MOST_VALUABLE_TICKET,
      "Review the first approval",
      "Which is most urgent?",
      "Open the Console",
    ];
  }
  if (blocked.length) {
    return [
      MOST_VALUABLE_TICKET,
      "Open the blocked ticket",
      "What's blocking us?",
      "Show in-progress work",
    ];
  }
  return [
    MOST_VALUABLE_TICKET,
    "What should we ship today?",
    "Open the Console",
    "Plan a ticket tree with me",
  ];
}

/**
 * One Baxter composer's local state: its draft, its attachments, its `/` menu,
 * and the props that wire all three into `StudioChatComposer`.
 *
 * Local to each composer so typing does not re-render the thread.
 */
function useBaxterComposer({
  commandOptions,
  onSend,
  sendable,
  turnInFlight,
  blocked,
  menu,
}: {
  commandOptions: ComposerHostOptions;
  onSend: ComposerSend;
  sendable: boolean;
  turnInFlight: boolean;
  blocked: boolean;
  menu: ReactNode;
}) {
  const [draft, setDraft] = useState("");
  const attachments = useComposerAttachments();
  const commands = useComposerCommands({
    ...commandOptions,
    value: draft,
    onChange: setDraft,
  });

  const filesMustWait = attachments.items.length > 0 && turnInFlight;
  const canSubmit = sendable && !filesMustWait;

  const submit = () => {
    const text = draft.trim();
    const files = attachments.items.map((item) => item.file);
    if ((!text && !files.length) || !canSubmit || blocked) return;
    setDraft("");
    attachments.clear();
    onSend(text, files);
  };

  return {
    value: draft,
    onChange: setDraft,
    onSubmit: submit,
    commands,
    canSendEmpty: attachments.items.length > 0,
    sendsWhileBusy: canSubmit,
    error: filesMustWait ? FILES_CANNOT_QUEUE : null,
    onFiles: attachments.add,
    accessory: <ComposerAttachmentTray items={attachments.items} onRemove={attachments.remove} />,
    // The paperclip is StudioChatComposer's own now, gated on the same
    // `onFiles` its drop path is, and it takes `disabled` from the composer.
    toolbar: menu,
  };
}

/** Owns draft locally so typing does not re-render the whole chat page. */
function BaxterHeroAsk({
  onSend,
  onStop,
  busy,
  sendable,
  turnInFlight,
  stopping = false,
  blocked = false,
  commandOptions,
  menu,
  prompts,
  placeholder = "What should we ship today?",
}: {
  onSend: ComposerSend;
  onStop?: () => void;
  busy: boolean;
  /** A message typed now goes somewhere, busy or not (`canSendMessage`). */
  sendable: boolean;
  /** A turn holds the thread, so what is sent now waits for its end. */
  turnInFlight: boolean;
  stopping?: boolean;
  /** No workspace resolved yet — nothing can answer the question. */
  blocked?: boolean;
  commandOptions: ComposerHostOptions;
  menu: ReactNode;
  prompts: ReactNode;
  placeholder?: string;
}) {
  const composer = useBaxterComposer({ commandOptions, onSend, sendable, turnInFlight, blocked, menu });

  return (
    <BaxterHero>
        <StudioChatComposer
          {...composer}
          onStop={onStop}
          placeholder={placeholder}
          sendLabel="Ask Baxter"
          isSending={busy}
          isStopping={stopping}
          disabled={blocked}
          variant="dock"
          iconOnlySend={false}
        />
        {prompts}
    </BaxterHero>
  );
}

/** Owns draft locally so typing does not re-render the message thread. */
function BaxterReplyDock({
  onSend,
  onStop,
  busy,
  sendable,
  turnInFlight,
  stopping = false,
  blocked = false,
  commandOptions,
  menu,
  prompts,
}: {
  onSend: ComposerSend;
  onStop?: () => void;
  busy: boolean;
  /** A message typed now goes somewhere, busy or not (`canSendMessage`). */
  sendable: boolean;
  /** A turn holds the thread, so what is sent now waits for its end. */
  turnInFlight: boolean;
  stopping?: boolean;
  /** No workspace resolved yet — nothing can answer the question. */
  blocked?: boolean;
  commandOptions: ComposerHostOptions;
  menu: ReactNode;
  prompts: ReactNode;
}) {
  const composer = useBaxterComposer({ commandOptions, onSend, sendable, turnInFlight, blocked, menu });

  return (
    <div className="baxter-chat-dock baxter-chat-dock--fade">
      <StudioChatComposer
        {...composer}
        onStop={onStop}
        placeholder="Reply to Baxter…"
        sendLabel="Send"
        isSending={busy}
        isStopping={stopping}
        disabled={blocked}
        variant="dock"
      />
      {prompts}
    </div>
  );
}

/** `/chat`: the chat view on the thread the scope picker has chosen. */
export function BaxterChatPage() {
  const { scope, initiatives } = useChatScope();
  const newChatWorkspaces = useNewChatWorkspaces();
  const chat = useBaxterChatSession(scope, { newChatWorkspaceSlugs: newChatWorkspaces.createSlugs });
  useChatSessionUrl(scope);
  return (
    <BaxterChatView
      scope={scope}
      initiatives={initiatives}
      chat={chat}
      globalThread
      newChatWorkspaces={newChatWorkspaces}
    />
  );
}

/**
 * The chat view, on whichever thread the caller binds: `/chat`'s own, or an
 * initiative's Baxter tab (`InitiativeDrivePage`), which is this same page on
 * that initiative's own thread rather than a second chat to keep in step.
 */
export function BaxterChatView({
  scope,
  initiatives,
  chat,
  globalThread = false,
  newChatWorkspaces,
}: {
  scope: string;
  initiatives: ChatScopeState["initiatives"];
  chat: BaxterChatSessionBinding;
  /**
   * The composer's workspace picker for a chat not yet created; `/chat` only.
   * A binding without one (an initiative's Baxter tab) has its scope fixed.
   */
  newChatWorkspaces?: NewChatWorkspaces;
  /**
   * The thread `/chat` shows, which the topbar's New chat and Home's hand-off
   * address through the store. Another binding owns neither: it starts its
   * own new chats, and Home's prompt is not for it.
   */
  globalThread?: boolean;
}) {
  const historyOpen = useUiStore((s) => s.baxterHistoryOpen);
  const setHistoryOpen = useUiStore((s) => s.setBaxterHistoryOpen);
  const unpublishedDelete = useUnpublishedChatDelete(chat.deleteSession);
  // A global chat spans workspaces, so it has none of its own: "" there.
  const isGlobal = isGlobalChatScope(scope);
  const onInitiative = chatScopeInitiativeId(scope) !== null;
  const workspaceSlug = chatScopeWorkspaceSlug(scope);
  // Where file mentions and notes resolve: the checkout the turns run in. For a
  // global chat that is its host, known once the first message creates the thread.
  const composerWorkspace = workspaceSlug || chat.snapshot?.host_workspace_slug || "";
  const resolveApproval = useApprovalResolution(undefined);

  /**
   * The primitive gallery only — a canned thread with nothing behind it.
   *
   * Real conversations live on the server and are read through `chat`; this
   * holds the one that has no server side, so opening the gallery cannot be
   * mistaken for a saved conversation or write one.
   */
  const [galleryTurns, setGalleryTurns] = useState<ChatTurn[] | null>(null);
  const [handOff, setHandOff] = useState<KeptHandOff | null>(null);
  // The hand-off's own window, create through POST. Page state rather than a
  // read of `chat.isBusy`, which cannot tell this send from an ordinary one —
  // and only this one must not offer Stop (`stopTurn` still names the previous
  // conversation's id until the create lands).
  const [handOffPending, setHandOffPending] = useState(false);
  const initialPromptRef = useRef(globalThread ? takeHomeBaxterPrompt() : "");
  const initialFilesRef = useRef<File[]>(globalThread ? takeHomeBaxterFiles() : []);
  const initialWorkspacesRef = useRef(globalThread ? takeHomeBaxterWorkspaces() : null);
  const resetNonce = useUiStore((s) => s.baxterChatResetNonce);
  const requestChatReset = useUiStore((s) => s.requestBaxterChatReset);
  const toggleHistory = useUiStore((s) => s.toggleBaxterHistory);
  const resetSeenRef = useRef(resetNonce);
  /**
   * The last reason `chat.error` reported.
   *
   * The hook owns the wording (the API's message, or its own "Failed to send
   * message" fallback) and clears it the moment a retry starts — but the kept
   * region has to keep saying what failed while that retry is in flight.
   */
  const lastHandOffReason = useRef("");
  const now = useMemo(() => new Date(), []);

  // The scope's inbox for the welcome summary / chips — not the interactive
  // Home-chat cards (those ride on the session snapshot). A global chat's is
  // every workspace's.
  const approvalsQ = useQuery({
    // Drawn in the welcome, with a retry, like the tickets below.
    meta: { suppressErrorToast: true },
    queryKey: ["baxter-chat-approvals"],
    queryFn: () => api.approvals(),
    refetchInterval: 15_000,
  });
  const ticketsQ = useQuery({
    meta: { suppressErrorToast: true },
    queryKey: ["baxter-chat-tickets", scope],
    queryFn: () =>
      api.tickets({
        workspace: workspaceSlug || undefined,
        state: ["in_progress", "blocked"],
      }),
    enabled: Boolean(scope),
    refetchInterval: 15_000,
  });
  const historyTicketsQ = useQuery({
    queryKey: ["baxter-chat-history-tickets", scope],
    queryFn: () => api.tickets({ workspace: workspaceSlug || undefined }),
    enabled: historyOpen && Boolean(scope),
    staleTime: 15_000,
  });

  const approvals = useMemo(
    () =>
      pendingApprovals(approvalsQ.data).filter(
        (a) => isGlobal || a.workspace_slug === workspaceSlug,
      ),
    [approvalsQ.data, isGlobal, workspaceSlug],
  );
  const tickets = useMemo(() => ticketsQ.data ?? [], [ticketsQ.data]);

  const inGallery = galleryTurns !== null;
  const turnApprovals = inGallery ? [] : chat.pendingApprovals;
  const busy = !inGallery && chat.isBusy;
  // The real thread's, gallery or not: a send from the gallery goes into it.
  const sendable = canSendMessage(chat);
  const turnInFlight = isTurnInFlight(chat);
  const wait =
    !inGallery && chat.snapshot?.run_status === "waiting" ? chat.snapshot.wait ?? null : null;
  const hasThread = inGallery ? galleryTurns.length > 0 : chat.messages.length > 0;
  // A turn waiting on the operator still owns the thread chrome — don't drop
  // back to the welcome hero while the approval card is the thing to answer.
  // A kept hand-off failure owns the thread chrome too: the welcome hero's
  // chips invite a different prompt, and the message that failed is the thing
  // in front of the operator.
  const keptHandOff = handOff && !handOff.dismissed ? handOff : null;
  const isEmpty = !hasThread && !busy && turnApprovals.length === 0 && !keptHandOff;
  const research = chat.mode === "research";
  // The garden's vines and composer sit on the thread's column edge, which the
  // thread's scrollbar gutter moves by a platform-dependent amount.
  const chatRef = useRef<HTMLDivElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  useScrollbarGutterVar(threadRef, chatRef, "--garden-sb");

  const waitingKnown = approvalsQ.data !== undefined && ticketsQ.data !== undefined;
  const approvalsFailure = usePolledReadFailure(approvalsQ, "baxter-chat-approvals", approvalsQ.data !== undefined).blocking;
  const ticketsFailure = usePolledReadFailure(ticketsQ, scope, ticketsQ.data !== undefined).blocking;
  const waitingFailures = [
    { what: "Approvals", failure: approvalsFailure, onRetry: approvalsQ.refetch },
    { what: "Tickets", failure: ticketsFailure, onRetry: ticketsQ.refetch },
  ].flatMap(({ what, failure, onRetry }) => (failure ? [{ what, error: failure.error, onRetry }] : []));

  const summaryLine = useMemo(() => {
    const parts: string[] = [];
    if (approvals.length) {
      parts.push(`${approvals.length} approval${approvals.length === 1 ? "" : "s"} waiting`);
    }
    const blocked = tickets.filter((t) => t.state === "blocked").length;
    const inProgress = tickets.filter((t) => t.state === "in_progress").length;
    if (blocked) parts.push(`${blocked} blocked`);
    if (inProgress) parts.push(`${inProgress} in progress`);
    // Zero is only good news once both have answered.
    if (!parts.length) {
      parts.push(waitingKnown ? "Nothing urgent — ask what we should ship next" : "Ask what we should ship next");
    }
    return parts.join(" · ");
  }, [approvals.length, tickets, waitingKnown]);

  const queueKey = scope ? composerQueueKey("baxter-home", chat.sessionId, scope) : null;
  const enqueueMessage = useComposerQueueStore((s) => s.enqueue);

  const respond = (prompt: string, skill = "", files: File[] = []) => {
    const content = prompt.trim();
    if ((!content && !files.length) || !sendable || !scope) return;
    // The server keeps plain text for the running turn's end, not a skill; the
    // composer's own queue keeps both, and sends them once the thread is idle.
    if (skill && turnInFlight && queueKey) {
      enqueueMessage(queueKey, content, skill);
      return;
    }
    // Sending from the gallery leaves it: the canned thread is a reference, not
    // a conversation to continue.
    setGalleryTurns(null);
    // A new send supersedes the hand-off's outcome, so this failure gets the
    // plain line rather than the kept-message region.
    setHandOff(null);
    void chat.send(content, { skill, files, queueIfBusy: chat.isBusy }).catch(() => {
      // silent-ok: `chat.error` renders the failure as `sendError` on this
      // page, and send carries meta.errorTitle so the global toast fires too.
    });
  };

  /**
   * The Home hand-off: a prompt stashed on Home, sent into a thread of its own.
   *
   * Not `respond()`, which is the continue-this-thread path. `chat.send` reads
   * the session id the hook closes over, and on arrival that is still the
   * conversation the operator left — the turn would be appended to it. Only
   * `chat.sendInNewChat` creates the target first and sends into the created id.
   *
   * A Retry re-runs this with the kept copy. It sends into the session the
   * hand-off already created when there is one, so a failed hand-off leaves at
   * most one session behind; the open id having moved off `leftSessionId` is
   * what says the create landed.
   */
  const runHandOff = (kept: KeptHandOff) => {
    setGalleryTurns(null);
    setHandOffPending(true);
    const created = chat.sessionId && chat.sessionId !== kept.leftSessionId ? chat.sessionId : "";
    const sent = created
      ? chat.send(kept.content, { files: kept.files })
      : chat.sendInNewChat(kept.content, { files: kept.files });
    void sent.then(
      () => {
        setHandOff(null);
        setHandOffPending(false);
      },
      () => {
        // Reported on the page by `sendError` below, from `chat.error`, as well
        // as by the global toast `meta.errorTitle` fires.
        setHandOff({ ...kept, dismissed: false });
        setHandOffPending(false);
      },
    );
  };

  const archive = useMemo<ChatArchive | null>(() => {
    if (!scope) return null;
    return {
      scope,
      sessionId: chat.sessionId,
      openSession: chat.openSession,
      startNewChat: chat.startNewChat,
      sendInNewChat: chat.sendInNewChat,
      forkSession: chat.forkSession,
      forkFromMessage: chat.forkFromMessage,
      runtime: chat.runtime,
      setRuntime: chat.setRuntime,
      isSavingRuntime: chat.isSavingRuntime,
    };
  }, [
    scope,
    chat.sessionId,
    chat.openSession,
    chat.startNewChat,
    chat.sendInNewChat,
    chat.forkSession,
    chat.forkFromMessage,
    chat.runtime,
    chat.setRuntime,
    chat.isSavingRuntime,
  ]);

  // Copy always; fork and "start as ticket" only on the real conversation —
  // the primitive gallery is a canned reference with no server side to branch.
  const messageActions = useChatMessageActions({
    workspaceSlug,
    archive,
    enabled: !inGallery,
  });

  const onAfterNewChat = useCallback(() => {
    setGalleryTurns(null);
    setHistoryOpen(false);
  }, [setHistoryOpen]);

  const commandActions = useComposerHostActions({
    workspaceSlug,
    ticketId: null,
    pendingApprovals: turnApprovals,
    archive,
    session: inGallery ? null : chat,
    onAfterNewChat,
  });

  const commandOptions: ComposerHostOptions = {
    workspaceSlug: composerWorkspace,
    queueKey,
    isBusy: busy,
    onSend: (content, skill) => respond(content, skill),
    // This is the one thread whose turn carries a skill to the agent.
    skillsEnabled: true,
    actions: commandActions,
  };

  const openPrimitiveGallery = () => {
    const liveTickets = historyTicketsQ.data ?? tickets;
    const sections = primitiveGallerySections({ tickets: liveTickets });
    setGalleryTurns(
      sections.flatMap((section, index) => [
        {
          id: `primitive-gallery-${section.id}-ask`,
          role: "user" as const,
          text: section.ask,
        },
        {
          id: `primitive-gallery-${section.id}-reply`,
          role: "assistant" as const,
          text: section.reply,
          parts: section.parts,
          suggestions:
            index === sections.length - 1
              ? ["Start a new chat", "Open the Console"]
              : undefined,
        },
      ]),
    );
    setHistoryOpen(false);
  };

  const startNewChat = () => {
    setGalleryTurns(null);
    chat.startNewChat();
  };

  useEffect(() => {
    if (!globalThread || resetNonce === resetSeenRef.current) return;
    resetSeenRef.current = resetNonce;
    startNewChat();
    // Only the nonce should trigger this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetNonce]);

  useEffect(() => {
    const handedOff = initialPromptRef.current;
    const handedOffFiles = initialFilesRef.current;
    if (!handedOff && !handedOffFiles.length) return;
    // A turn's approval card is snapshotted from the inbox, so bootstrapping
    // before it lands would strip the first reply of its context.
    if (!scope || approvalsQ.isLoading) return;
    // Home's picked workspaces first: moving the scope re-renders this page on
    // the archive the new thread belongs in, and this effect runs again there.
    const wanted = initialWorkspacesRef.current;
    initialWorkspacesRef.current = null;
    if (wanted !== null && newChatWorkspaces && !sameSelection(wanted, newChatWorkspaces.value)) {
      newChatWorkspaces.apply(wanted);
      return;
    }
    initialPromptRef.current = "";
    initialFilesRef.current = [];
    runHandOff({
      content: handedOff,
      files: handedOffFiles,
      leftSessionId: chat.sessionId,
      dismissed: false,
    });
    // Bootstrap once the scope and its inbox are known, and again once Home's
    // workspaces have moved the scope or the focus the create will send.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scope, approvalsQ.isLoading, newChatWorkspaces?.createSlugs]);

  const threadMessages = useMemo(
    () =>
      galleryTurns
        ? galleryTurns.map((t) => ({
            id: t.id,
            role: t.role,
            content: t.text,
            parts: t.parts,
          }))
        : chat.messages,
    [galleryTurns, chat.messages],
  );

  // The one set of one-click prompts: what the latest reply calls for, then what
  // the workspace's state does (approvals, blocked work).
  const prompts = useMemo<readonly string[]>(() => {
    if (galleryTurns) {
      return (
        [...galleryTurns]
          .reverse()
          .find((t) => t.role === "assistant" && t.suggestions?.length)?.suggestions ??
        EMPTY_CHIPS
      );
    }
    // A research thread asks about other projects; the workspace's tickets are not its openers.
    if (chat.mode === "research" && !hasThread) return TRY_ASKING[BAXTER_RESEARCH];
    // A chat on an initiative opens on finishing it, not on the workspace's backlog.
    if (!hasThread) return onInitiative ? TRY_ASKING[INITIATIVE_TRIAGE] : EMPTY_CHIPS;
    const openers =
      chat.mode === "research" ? TRY_ASKING[BAXTER_RESEARCH] : suggestionChips(approvals, tickets);
    return withReplyPrompts(openers, chat.messages).slice(0, PROMPT_LIMIT);
  }, [galleryTurns, hasThread, onInitiative, approvals, tickets, chat.messages, chat.mode]);

  const promptsDisabled = turnInFlight || !scope;
  // One place at a time: the workbench while it is open, under the composer
  // while it is closed — so closing the workbench never takes the prompts away.
  const promptRow = (
    <ChatPromptRow prompts={prompts} disabled={promptsDisabled} onPick={(text) => respond(text)} />
  );

  // The server's attachments per user turn; the thread view does not carry them.
  const attachmentsByMessage = useMemo(
    () =>
      new Map(
        inGallery
          ? []
          : (chat.snapshot?.messages ?? [])
              .filter((m) => m.attachments?.length)
              .map((m) => [m.id, m.attachments ?? []] as const),
      ),
    [inGallery, chat.snapshot?.messages],
  );

  const workbench = useChatWorkbenchState({ scope, chat, initiatives });

  const {
    open: workbenchOpen,
    overlays: workbenchOverlays,
    setOpen: setWorkbenchOpen,
  } = useChatWorkbench();

  const panelControls = (
    <ChatPanelControls
      workbenchOpen={workbenchOpen}
      historyOpen={historyOpen}
      onToggleWorkbench={() => setWorkbenchOpen(!workbenchOpen)}
      onToggleHistory={toggleHistory}
      onNewChat={globalThread ? requestChatReset : startNewChat}
    />
  );

  const jumpToMessage = useCallback((messageId: string) => showChatMessage(messageId), []);

  // Only while there is no thread: once there is, its Scope card edits the focus.
  const workspacePicker =
    newChatWorkspaces && !chat.sessionId ? (
      <ChatWorkspacePicker
        value={newChatWorkspaces.value}
        fallbackLabel={chatScopeLabel(scope, initiatives)}
        onChange={newChatWorkspaces.apply}
        disabled={busy}
      />
    ) : null;

  const composerMenu = (
    <ChatComposerMenu
      workspaceSlug={workspaceSlug}
      sessionId={inGallery ? "" : chat.sessionId}
      title={chat.title}
      workbenchOpen={workbenchOpen}
      onToggleWorkbench={() => setWorkbenchOpen(!workbenchOpen)}
      onOpenHistory={() => setHistoryOpen(true)}
      onNewChat={startNewChat}
      onOpenGallery={openPrimitiveGallery}
    />
  );

  /**
   * A failed send, shown as chrome rather than as a reply.
   *
   * The old page pushed the error into the thread as an assistant turn; with
   * the thread server-owned that would be a message Baxter never sent, and it
   * would vanish on the next read anyway.
   */
  if (chat.error) lastHandOffReason.current = chat.error;
  const handOffReason = chat.error || lastHandOffReason.current || "Failed to send message";
  let sendError: ReactNode = null;
  if (keptHandOff) {
    // The hand-off's message is in no composer — the page is holding it — so
    // this failure gets the message back and the two things to do with it.
    sendError = (
      <div className="baxter-chat-error baxter-chat-error--kept" role="alert">
        <p>{`Couldn't start that chat: ${handOffReason}. Your message is kept.`}</p>
        <div className="baxter-chat-error-actions">
          <Button variant="plain" onClick={() => runHandOff(keptHandOff)} disabled={chat.isBusy}>
            Retry
          </Button>
          <Button
            variant="plain"
            onClick={() => setHandOff({ ...keptHandOff, dismissed: true })}
          >
            Discard
          </Button>
        </div>
      </div>
    );
  } else if (!handOff && chat.error) {
    // Every other failure: the draft that failed is still in the composer the
    // operator typed it into, so the line is all this has to add.
    sendError = (
      <p className="baxter-chat-error" role="alert">
        {chat.error}
      </p>
    );
  }

  const stopTurn = () =>
    void chat.stop().catch(() => {
      // silent-ok: stop is a mutation with meta.errorTitle, so the
      // global MutationCache toast reports a stop that did not take.
    });

  return (
    <div className="baxter-chat-layout">
      <div ref={chatRef} className={`baxter-chat${isEmpty ? "" : " baxter-chat--garden"}`}>
        {isEmpty ? (
          <div className="baxter-chat-welcome">
            <BaxterWelcomeIntro
              now={now}
              summary={research ? RESEARCH_SUMMARY : summaryLine}
              note={
                <>
                  <ChatScopeNote
                    scope={scope}
                    initiatives={initiatives}
                    workspaceSlugs={newChatWorkspaces?.createSlugs}
                    hostSlug={chat.snapshot?.host_workspace_slug ?? null}
                  />
                  {waitingFailures.map((failure) => (
                    <LoadFailed key={failure.what} line {...failure} />
                  ))}
                </>
              }
            />

            <BaxterHeroAsk
              onSend={(text, files) => respond(text, "", files)}
              onStop={handOffPending ? undefined : stopTurn}
              busy={busy}
              sendable={sendable}
              turnInFlight={turnInFlight}
              stopping={chat.isStopping}
              blocked={!scope}
              commandOptions={commandOptions}
              menu={
                <>
                  {workspacePicker}
                  {composerMenu}
                </>
              }
              prompts={workbenchOpen ? null : promptRow}
              placeholder={research ? "Which projects do what you need?" : undefined}
            />
            {sendError}
          </div>
        ) : (
          <>
            {/* Baxter's garden (Mock 4): the vines hang on this frame,
                which does not scroll, so they stay put while the thread moves
                under them. Decoration only; see BaxterChatGarden.css. */}
            <div className="baxter-chat-garden">
            <div ref={threadRef} className="baxter-chat-thread baxter-chat-thread--faded" aria-live="polite">
              <StudioChatMessages
                messages={threadMessages}
                earlierHistory={inGallery ? undefined : chat.earlierHistory}
                isThinking={
                  showsChatWalker(busy, chat.snapshot?.run_status) && turnApprovals.length === 0
                }
                trailingStatus={wait ? <ChatWaitCard wait={wait} scope={scope} /> : null}
                activeTurnId={inGallery ? null : chat.activeTurnId}
                thinkingMessage="Baxter is looking…"
                thinkingSub="Fetching a reply from your workspace model"
                thinkingActivity="typing"
                assistantLabel="Baxter"
                showAssistantAvatar={false}
                messageActions={messageActions}
                onPrimitiveSubmit={(content, options) => {
                  // A gallery card is an example: answering it leaves the gallery
                  // and starts a real turn, naming no question the server stored.
                  const answersQuestion = inGallery ? undefined : options?.answersQuestion;
                  const sent = sendCardAnswer({ ...chat, isBusy: busy }, content, answersQuestion, {
                    agentName: TRIAGE_AGENT_NAME,
                  });
                  if (inGallery) setGalleryTurns(null);
                  return sent;
                }}
                renderAfterMessage={(message) => {
                  const sent = attachmentsByMessage.get(message.id);
                  return sent ? (
                    <MessageAttachments
                      attachments={sent}
                      scope={scope}
                      sessionId={chat.sessionId}
                    />
                  ) : null;
                }}
                // AskUserQuestion / permissions arrive as approvals, not messages.
                // Render them as the agent's ask at the end of the thread — not a
                // chrome strip layered above the conversation.
                trailingAsk={
                  turnApprovals.length ? (
                    <PendingApprovalsSection
                      variant="ask"
                      approvals={turnApprovals}
                      submittingApprovalId={
                        resolveApproval.isPending
                          ? resolveApproval.variables?.id ?? null
                          : null
                      }
                      submitError={
                        resolveApproval.isError
                          ? formatApprovalResolveError(resolveApproval.error)
                          : null
                      }
                      onApprove={(approval, payload) =>
                        resolveApproval.mutate({
                          id: approval.id,
                          action: "approve",
                          ...payload,
                        })
                      }
                      onRecheck={(approval, payload) =>
                        resolveApproval.mutate({
                          id: approval.id,
                          action: "recheck",
                          ...payload,
                        })
                      }
                      onReject={(approval, payload) =>
                        resolveApproval.mutate({
                          id: approval.id,
                          action: "reject",
                          ...payload,
                        })
                      }
                      onOpenReview={navigateToReview}
                    />
                  ) : null
                }
              />
            </div>
            </div>

            {sendError}
            <BaxterReplyDock
              onSend={(text, files) => respond(text, "", files)}
              onStop={handOffPending ? undefined : stopTurn}
              busy={busy}
              sendable={sendable}
              turnInFlight={turnInFlight}
              stopping={chat.isStopping}
              blocked={!scope}
              commandOptions={commandOptions}
              menu={composerMenu}
              prompts={workbenchOpen ? null : promptRow}
            />
          </>
        )}
      </div>
      {workbenchOpen ? null : <div className="baxter-chat-panel-controls">{panelControls}</div>}
      {workbenchOpen ? (
        <ChatSideCard
          overlay={workbenchOverlays}
          prompts={prompts}
          promptsDisabled={promptsDisabled}
          onPrompt={(text) => respond(text)}
          onJumpTo={jumpToMessage}
          onOpenGallery={openPrimitiveGallery}
          onCollapse={() => setWorkbenchOpen(false)}
          controls={panelControls}
          workbench={workbench}
          sessionId={chat.sessionId}
        />
      ) : null}
      <ChatHistorySidebar
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        onOpenPrimitiveGallery={openPrimitiveGallery}
        scope={scope}
        activeSessionId={galleryTurns ? "" : chat.sessionId}
        onSelectSession={(id) => {
          setGalleryTurns(null);
          chat.openSession(id);
          setHistoryOpen(false);
        }}
        onDeleteSession={unpublishedDelete.requestDelete}
      />
      {unpublishedDelete.dialog}
    </div>
  );
}
