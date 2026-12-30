import type { ReactNode } from "react";
import { Fragment, memo, useEffect, useMemo, useRef, useState } from "react";

import { useChatTurnThinking } from "../../hooks/useChatTurnThinking";
import type { ComposerCommandsBinding } from "../../hooks/useComposerCommands";
import { BaxterAvatar, type BaxterAvatarState } from "../chat/BaxterAvatar";
import {
  ChatMessageActions,
  type ChatMessageActionHandlers,
} from "../chat/ChatMessageActions";
import { ComposerAttachButton } from "../chat/ComposerAttachments";
import { ComposerCommandMenu } from "../chat/ComposerCommandMenu";
import { ComposerStrip } from "../chat/ComposerStrip";
import { DriveActivityRow } from "../chat/DriveActivityRow";
import { GardenBed } from "../chat/GardenBed";
import { LiveThinkingStream } from "../chat/LiveThinkingStream";
import { MarkdownContent } from "../chat/MarkdownContent";
import { NoticeRun } from "../chat/NoticeRun";
import { groupNoticeRuns } from "../chat/noticeRuns";
import { SendIcon } from "../chat/SendIcon";
import { StreamingReply } from "../chat/StreamingReply";
import { PrimitiveParts } from "../chat/primitives/PrimitiveParts";
import { Button } from "../ui/Button";
import { joinClasses } from "../ui/classNames";
import {
  agentPlanIdentity,
  agentPlanPartKey,
  agentPlanRequestTask,
  agentPlanRunSummary,
  supersededAgentPlanKeys,
  withLivePlans,
} from "../chat/primitives/agentPlan";
import { widestPrimitiveSize } from "../chat/primitives/primitiveFrame";
import { SupersededPrCycles, supersededPrCycleParts } from "../chat/primitives/prCycleThread";
import { replyFor } from "../chat/primitives/replyBinding";
import type { ChatPart, ThreadPrimitiveSubmit } from "../chat/primitives/types";
import {
  chatMessageBody,
  chatRoleLabel,
  isUserChatRole,
  laterUserReplies,
  type ChatMessageView,
} from "../chat/chatUtils";
import { useStickToBottom } from "../chat/useStickToBottom";
import { EarlierHistoryRow, JumpToLatest } from "../chat/ThreadHistoryControls";
import type { ChatEarlierHistory } from "../../lib/chatSession";
import { scrollScrollerToBottom } from "../../lib/scrollWithin";
import { Textarea } from "../ui/Textarea";
import { NothingYet } from "../garden/GardenState";
import "../chat/ChatLook.css";

/** Copy alone — the row every turn gets when the host adds nothing to it. */
const NO_MESSAGE_HANDLERS: ChatMessageActionHandlers = {};

export type StudioAssistantActivity = "thinking" | "typing";

export type StudioChatComposerVariant = "panel" | "dock";

function latestAssistantMessageId(messages: ChatMessageView[]): string | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    if (!isUserChatRole(messages[i].role)) return messages[i].id;
  }
  return null;
}

function useRespondingFlash(messages: ChatMessageView[], isBusy: boolean): boolean {
  const latestId = latestAssistantMessageId(messages);
  const previousIdRef = useRef<string | null>(latestId);
  const [flash, setFlash] = useState(false);

  useEffect(() => {
    const previousId = previousIdRef.current;
    previousIdRef.current = latestId;

    if (isBusy || !latestId || latestId === previousId) return;

    setFlash(true);
    const timer = window.setTimeout(() => setFlash(false), 1600);
    return () => window.clearTimeout(timer);
  }, [isBusy, latestId]);

  useEffect(() => {
    if (isBusy) setFlash(false);
  }, [isBusy]);

  return flash && !isBusy;
}

export const StudioChatMessages = memo(function StudioChatMessages({
  messages,
  emptyMessage,
  isThinking,
  thinkingMessage = "Assistant is thinking…",
  thinkingSub = "Working on a reply…",
  thinkingActivity = "thinking",
  assistantLabel = "Assistant",
  activeTurnId,
  autoScroll = true,
  className,
  messageActions,
  renderAfterMessage,
  afterTurn,
  leadingContent,
  trailingActivity,
  trailingAsk,
  trailingStatus,
  showAssistantAvatar = true,
  onPrimitiveSubmit,
  earlierHistory,
  tabIndex,
  role,
  "aria-label": ariaLabel,
}: {
  messages: ChatMessageView[];
  emptyMessage?: string;
  isThinking?: boolean;
  thinkingMessage?: string;
  thinkingSub?: string;
  /** Which busy animation to play while waiting for the assistant. */
  thinkingActivity?: StudioAssistantActivity;
  assistantLabel?: string;
  /**
   * The turn in flight, from the surface's snapshot (`active_turn_id`, or
   * `active_run_id` for ticket triage). Given one, the busy state shows the
   * agent's reasoning as it arrives instead of a fixed "working…" line.
   */
  activeTurnId?: string | null;
  autoScroll?: boolean;
  className?: string;
  /**
   * Per-reply actions (fork, file as a ticket). Copy is offered whenever this
   * is passed at all; the rest appear only for the handlers the host supplies.
   * Omit entirely on a surface where a reply is not actionable.
   */
  messageActions?: ChatMessageActionHandlers;
  renderAfterMessage?: (message: ChatMessageView) => ReactNode;
  /**
   * Content between this message's turn and the next, at the thread's full
   * width: unlike `renderAfterMessage`, which sits inside the turn's row.
   */
  afterTurn?: (message: ChatMessageView) => ReactNode;
  /**
   * What happened before the first message, in the thread's own order: a
   * ticket's run steps that ended before anyone wrote, for instance.
   */
  leadingContent?: ReactNode;
  /**
   * Work still in flight after the last message, such as a running stage. It
   * stays below every message, so what is live is always the newest thing.
   */
  trailingActivity?: ReactNode;
  /**
   * Live decisions waiting on the operator (AskUserQuestion, permissions).
   * Rendered as a trailing assistant turn inside the thread — not chrome
   * layered above it.
   */
  trailingAsk?: ReactNode;
  /**
   * A wait (or similar) after the last message: not thinking, not an ask.
   * Rendered as the host's own status row.
   */
  trailingStatus?: ReactNode;
  /** When false, assistant turns are bubble-only (Baxter main chat look). */
  showAssistantAvatar?: boolean;
  /**
   * Lets interactive primitives, such as Q&A, send a user reply. A card in a
   * settled message sends it with that message's id as `answersQuestion`.
   */
  onPrimitiveSubmit?: ThreadPrimitiveSubmit;
  /**
   * Older history still on the server, for a thread loaded a page at a time
   * (`ChatSession.earlierHistory`). Offered above the oldest loaded turn.
   */
  earlierHistory?: ChatEarlierHistory;
  /**
   * Makes the scroller itself a tab stop, for a host whose thread can hold
   * nothing focusable (plain-text replies): without one, arrow keys and Page
   * Up/Down cannot scroll it. Pair it with `scroll-focus-ring` in `className`.
   */
  tabIndex?: number;
  /** With `tabIndex`: `"group"`, so the focused scroller announces its name. */
  role?: "group";
  "aria-label"?: string;
}) {
  const listRef = useRef<HTMLDivElement | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const responding = useRespondingFlash(messages, Boolean(isThinking));
  const latestAssistantId = latestAssistantMessageId(messages);
  // Only while the turn is actually in flight: a settled turn's id would keep
  // a socket open against a channel that has already closed.
  const thinking = useChatTurnThinking(isThinking ? activeTurnId : null);
  // Activity alone is not enough to replace the placeholder: a header over an
  // empty box reads as broken. There has to be something to actually read.
  const hasLiveThinking = Boolean(thinking.content.trim() || thinking.answer.trim());
  const hasTrailingAsk = Boolean(trailingAsk);
  const hasTrailingStatus = Boolean(trailingStatus);
  const hasActivity = Boolean(leadingContent) || Boolean(trailingActivity);
  // A re-emitted execution plan replaces its earlier card rather than stacking
  // another one, so only the newest copy stays live in the thread.
  const supersededPlans = useMemo(() => supersededAgentPlanKeys(messages), [messages]);
  // A plan executing in this turn checks steps off before the turn settles;
  // the thread's card shows that progress rather than its stored 0/n.
  const shownMessages = useMemo(
    () => withLivePlans(messages, thinking.plans, supersededPlans),
    [messages, thinking.plans, supersededPlans],
  );
  // Which later user reply, if any, answers each message's cards. The same pass
  // `primitiveHistory` runs for the dock's artifacts panel, so the two surfaces
  // cannot disagree about a card they both render.
  const laterReplies = useMemo(() => laterUserReplies(shownMessages), [shownMessages]);
  // Many notices in a row from the control plane read as one row (`NoticeRun`).
  const threadItems = useMemo(() => groupNoticeRuns(shownMessages), [shownMessages]);
  // A push a later push of the same branch replaced collapses its card.
  const supersededPrCycles = useMemo(() => supersededPrCycleParts(shownMessages), [shownMessages]);
  const threadPlanIdentities = useMemo(
    () =>
      new Set(
        messages.flatMap((message) =>
          (message.parts ?? []).map(agentPlanIdentity).filter((id): id is string => id !== null),
        ),
      ),
    [messages],
  );

  // Message *count* is the wrong trigger on its own: a reply streams in, a
  // thinking card unfolds, a primitive finishes loading and grows — the thread
  // gets taller with no new message, and the bottom slides out of view. The
  // list's own height is what has to be watched.
  //
  // The newest message's id, not the count: loading older history raises the
  // count too, and that must leave the operator where they are reading.
  const { awayFromBottom } = useStickToBottom(
    listRef,
    bottomRef,
    autoScroll,
    [messages[messages.length - 1]?.id ?? null, isThinking, hasTrailingAsk, hasTrailingStatus, hasActivity],
    messages[0]?.id ?? null,
  );
  const jumpToLatest = () => {
    if (bottomRef.current) scrollScrollerToBottom(bottomRef.current, "smooth");
  };

  const busyState: BaxterAvatarState = thinkingActivity === "typing" ? "typing" : "thinking";
  const activeState: BaxterAvatarState = isThinking ? busyState : responding ? "responding" : "idle";

  if (messages.length === 0 && !isThinking && !hasTrailingAsk && !hasTrailingStatus && !hasActivity) {
    return (
      <div
        ref={listRef}
        className={["lg-chat-messages", "studio-chat-messages", className].filter(Boolean).join(" ")}
        tabIndex={tabIndex}
        role={role}
        aria-label={ariaLabel}
      >
        {/* A caller's own words say why there is no conversation to show, which is not "none yet". */}
        {emptyMessage === undefined ? (
          <NothingYet title="No messages yet" action={null} />
        ) : (
          <p className="lg-chat-messages-empty studio-chat-messages-empty">{emptyMessage}</p>
        )}
        <div ref={bottomRef} className="lg-chat-messages-tail studio-chat-messages-tail" aria-hidden />
      </div>
    );
  }

  // One message's turn; `afterTurn` content goes between turns, not inside one.
  const renderTurn = (message: ChatMessageView) => {
        // A drive wake is the control plane's own activity, drawn as a row
        // rather than as a turn Baxter wrote.
        if (message.wake) {
          return (
            <DriveActivityRow
              key={message.id}
              wake={message.wake}
              content={chatMessageBody(message)}
              messageId={message.id}
            />
          );
        }
        const isUser = isUserChatRole(message.role);
        const body = chatMessageBody(message);
        const parts = message.parts;
        // Reasoning reads before the conclusion it produced, so the turn's
        // thinking card leads rather than trailing the other primitives.
        const leadingParts = (parts ?? []).filter((p) => p.primitive === "thinking");
        const nonTextParts = (parts ?? []).filter(
          (p, index) =>
            p.primitive !== "text" &&
            p.primitive !== "thinking" &&
            !supersededPlans.has(agentPlanPartKey(message.id, index)),
        );
        const hasNonTextParts = nonTextParts.length > 0;
        const laterUserReply = laterReplies.get(message.id) ?? null;
        const submitReply = replyFor(onPrimitiveSubmit, message.id);
        const partsSize = widestPrimitiveSize(nonTextParts);
        const leadingReasoning = leadingParts.length ? (
          <PrimitiveParts parts={leadingParts} onSubmit={onPrimitiveSubmit} laterUserReply={null} />
        ) : null;
        const textBody =
          parts?.length && hasNonTextParts
            ? parts
                .filter((p): p is Extract<ChatPart, { primitive: "text" }> => p.primitive === "text")
                .map((p) => p.content)
                .join("\n\n")
                .trim() || ""
            : body;
        // A turn that is only a card — an aside, a gate, a ticket — has no text
        // part, so `textBody` is empty and the avatar row used to render a bare
        // `flex: 1` spacer with the card stacked beneath it. That left the
        // avatar hanging a whole row above the only thing it labels. With
        // nothing to say, the card *is* the reply, so it goes in the row.
        //
        // Regular width only. A wide or full card is meant to spend the whole
        // column, and the row is capped at the reading measure — inlining one
        // there would take back the width it asked for.
        const cardIsTheReply = !textBody && hasNonTextParts && partsSize === "regular";

        if (isUser) {
          // Pressing Run posts the full plan so the agent has the steps
          // verbatim; the operator did not type it, so it reads as an action.
          const runSummary = agentPlanRunSummary(body);
          // `/oneshot` wraps the task in instructions for the agent. The
          // operator typed the task, so that is what the thread shows — the
          // chip says the turn asked for a plan, and `title` keeps the real
          // payload one hover away.
          const oneShotTask = runSummary ? null : agentPlanRequestTask(body);
          return (
            // Addressable like a reply: the Artifacts tab's "Show in chat" leads
            // to the turn that sent an image.
            <div key={message.id} data-message-id={message.id} className="lg-chat-turn lg-chat-turn--user">
              <div className="lg-chat-user-col">
                {runSummary ? (
                  <div className="lg-chat-action-chip" title={body}>
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
                      <path d="M8 5v14l11-7z" />
                    </svg>
                    <span>
                      Ran {runSummary.title}
                      {runSummary.steps
                        ? ` · ${runSummary.steps} step${runSummary.steps === 1 ? "" : "s"}`
                        : ""}
                    </span>
                  </div>
                ) : oneShotTask ? (
                  <div className="lg-chat-user-stack">
                    <div className="lg-chat-action-chip" title={body}>
                      <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
                        <path d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z" />
                      </svg>
                      <span>Asked for a plan</span>
                    </div>
                    <div className="lg-chat-user-bubble">
                      <MarkdownContent content={oneShotTask} />
                    </div>
                  </div>
                ) : (
                  <div className="lg-chat-user-bubble">
                    <MarkdownContent content={body} />
                  </div>
                )}
                {message.queued ? (
                  <p className="lg-chat-queued-note" role="status">
                    Queued: sends when {assistantLabel} finishes this turn
                  </p>
                ) : null}
                {/* Copy only: forking or filing what the operator typed is not
                    something any surface offers. */}
                <ChatMessageActions message={message} body={body} handlers={NO_MESSAGE_HANDLERS} />
              </div>
              {renderAfterMessage?.(message)}
            </div>
          );
        }

        const state =
          !isThinking && message.id === latestAssistantId ? activeState : "idle";
        // Inside the assistant column, not beside it: the turn itself is a flex
        // row, so a sibling here would sit to the right of the reply rather
        // than under it — and the column's avatar gutter is what lines the row
        // up with the prose it acts on.
        // Copy needs nothing from the host, so every thread gets the row; a
        // host's handlers only add Fork and Start as ticket to it.
        const actionsRow = (
          <ChatMessageActions
            message={message}
            body={textBody || body}
            handlers={messageActions ?? NO_MESSAGE_HANDLERS}
          />
        );
        const roleLabel =
          message.role === "system" ? (
            <p className="lg-chat-role">{chatRoleLabel(message.role, assistantLabel)}</p>
          ) : null;
        const reply = (
          <>
            {roleLabel}
            {leadingReasoning}
            {textBody ? (
              <div className="lg-chat-reply">
                <MarkdownContent content={textBody} />
              </div>
            ) : null}
            {hasNonTextParts ? (
              <PrimitiveParts
                parts={nonTextParts}
                submitFor={submitReply}
                laterUserReply={laterUserReply}
              />
            ) : null}
          </>
        );
        return (
          <div
            key={message.id}
            data-message-id={message.id}
            className={[
              "lg-chat-turn",
              "lg-chat-turn--assistant",
              partsSize === "regular" ? null : `lg-chat-turn--${partsSize}`,
            ]
              .filter(Boolean)
              .join(" ")}
          >
            {showAssistantAvatar ? (
              <div className="lg-chat-assistant-col lg-chat-assistant-col--avatar">
                {roleLabel}
                {leadingReasoning}
                <div className="lg-chat-assistant-row studio-chat-msg-row">
                  <BaxterAvatar variant="head" state={state} label={assistantLabel} />
                  {textBody ? (
                    <div className="lg-chat-reply">
                      <MarkdownContent content={textBody} />
                    </div>
                  ) : cardIsTheReply ? (
                    <div className="lg-chat-assistant-cards">
                      <PrimitiveParts
                        parts={nonTextParts}
                        submitFor={submitReply}
                        laterUserReply={laterUserReply}
                      />
                    </div>
                  ) : (
                    <div style={{ flex: 1 }} />
                  )}
                </div>
                {hasNonTextParts && !cardIsTheReply ? (
                  <PrimitiveParts
                    parts={nonTextParts}
                    submitFor={submitReply}
                    laterUserReply={laterUserReply}
                  />
                ) : null}
                {actionsRow}
              </div>
            ) : (
              <div className="lg-chat-assistant-col">
                {reply}
                {actionsRow}
              </div>
            )}
            {renderAfterMessage?.(message)}
          </div>
        );
  };

  return (
    <div
      ref={listRef}
      className={["lg-chat-messages", "studio-chat-messages", className].filter(Boolean).join(" ")}
      tabIndex={tabIndex}
      role={role}
      aria-label={ariaLabel}
    >
      {leadingContent}
      <EarlierHistoryRow history={earlierHistory} />
      <SupersededPrCycles.Provider value={supersededPrCycles}>
        {threadItems.map((item) =>
          item.kind === "message" ? (
            <Fragment key={item.message.id}>
              {renderTurn(item.message)}
              {afterTurn?.(item.message)}
            </Fragment>
          ) : (
            // Keyed by the run's first notice, so a notice joining the run
            // keeps it open or closed as the operator left it.
            <Fragment key={item.messages[0].id}>
              <NoticeRun messages={item.messages} renderTurn={renderTurn} />
              {item.messages.map((message) => (
                <Fragment key={message.id}>{afterTurn?.(message)}</Fragment>
              ))}
            </Fragment>
          ),
        )}
      </SupersededPrCycles.Provider>
      {trailingActivity}
      {hasTrailingAsk ? (
        <div key="lg-chat-trailing-ask" className="lg-chat-turn lg-chat-turn--assistant lg-chat-turn--ask">
          <div
            className={`lg-chat-assistant-col${showAssistantAvatar ? " lg-chat-assistant-col--avatar" : ""}`}
          >
            {showAssistantAvatar ? (
              <div className="lg-chat-assistant-row studio-chat-msg-row">
                <BaxterAvatar variant="head" state="idle" label={assistantLabel} />
              </div>
            ) : null}
            <div className="lg-chat-ask-cue bud">Waiting on you</div>
            {trailingAsk}
          </div>
        </div>
      ) : null}
      {hasTrailingStatus ? (
        <div key="lg-chat-trailing-status">{trailingStatus}</div>
      ) : null}
      {isThinking ? (
        <div
          key="lg-chat-thinking"
          className="lg-chat-turn lg-chat-turn--assistant"
          role="status"
          aria-live="polite"
        >
          <div className="lg-chat-loading">
            {showAssistantAvatar ? (
              <div className="lg-chat-loading-header studio-chat-msg-row studio-chat-thinking-row">
                <BaxterAvatar variant="head" state={busyState} label={assistantLabel} />
                <p className="lg-chat-loading-title">{thinkingMessage}</p>
              </div>
            ) : (
              <p className="lg-chat-loading-title">{thinkingMessage}</p>
            )}
            {hasLiveThinking ? (
              // The pacing walker is a stand-in for not knowing what the agent
              // is doing. Once it is telling us, showing both is noise.
              <>
                {thinking.content.trim() ? (
                  <LiveThinkingStream
                    content={thinking.content}
                    activity={thinking.activity}
                    label={assistantLabel}
                  />
                ) : null}
                {thinking.answer.trim() ? (
                  // The reply as it forms: finished blocks and cards render as
                  // they will settle; only the block in progress is plain text.
                  <StreamingReply
                    answer={thinking.answer}
                    plans={thinking.plans}
                    threadPlanIdentities={threadPlanIdentities}
                    onPrimitiveSubmit={onPrimitiveSubmit}
                  />
                ) : null}
              </>
            ) : (
              <>
                <div className="lg-chat-loading-track" aria-hidden>
                  <GardenBed />
                  <div className="lg-chat-loading-walker">
                    {/* Always the walk cycle: the track paces this avatar from
                        end to end, and `thinking` is the sleep row — which read
                        as a bug on the surfaces that pass it (triage). The
                        turn's own state stays on the head avatar above. */}
                    <BaxterAvatar
                      variant="full"
                      state="walking"
                      size={56}
                      label={assistantLabel}
                    />
                  </div>
                </div>
                <p className="lg-chat-loading-sub">{thinkingSub}</p>
              </>
            )}
          </div>
        </div>
      ) : null}
      {autoScroll ? <JumpToLatest visible={awayFromBottom} onJump={jumpToLatest} /> : null}
      <div ref={bottomRef} className="lg-chat-messages-tail studio-chat-messages-tail" aria-hidden />
    </div>
  );
});


/** How tall a dense composer's box grows before it scrolls — about eight lines. */
const DENSE_MAX_INPUT_PX = 168;
export function StudioChatComposer({
  value,
  onChange,
  onSubmit,
  onStop,
  placeholder,
  isSending,
  isStopping,
  disabled,
  sendLabel = "Send",
  sendingLabel = "Sending…",
  stopLabel = "Stop",
  toolbar,
  error,
  variant = "panel",
  showShortcut,
  iconOnlySend,
  commands,
  dense = false,
  accessory,
  onFiles,
  canSendEmpty = false,
  sendsWhileBusy = false,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  /** When set, the send control becomes Stop while a turn is in flight. */
  onStop?: () => void;
  placeholder?: string;
  isSending?: boolean;
  isStopping?: boolean;
  disabled?: boolean;
  sendLabel?: string;
  sendingLabel?: string;
  stopLabel?: string;
  toolbar?: ReactNode;
  error?: string | null;
  /** `panel` for side panes; `dock` for the floating bottom composer. */
  variant?: StudioChatComposerVariant;
  showShortcut?: boolean;
  /** Round icon send button (Baxter main chat). Default when variant is dock. */
  iconOnlySend?: boolean;
  /**
   * `/` commands and `@` references, from `useComposerCommands`.
   *
   * Optional because not every composer belongs to a conversation that can act
   * on them — a surface without one gets a plain composer rather than a menu
   * whose entries would do nothing.
   */
  commands?: ComposerCommandsBinding;
  /**
   * Shrink the box for a container that has little height to give.
   *
   * Orthogonal to `variant`, which decides *shape* — how the send control
   * reads, how many rows the box opens on. This decides size, and the two are
   * independent: a pane wants the dock's round send and one row, at two thirds
   * the height. A caller that needed both would otherwise have to reach into
   * `.lg-chat-composer` from its own stylesheet, which is how this started.
   */
  dense?: boolean;
  /** Rendered inside the box above the input — the attachment tray, today. */
  accessory?: ReactNode;
  /** Files pasted or dropped onto the box. Absent, both behave as before. */
  onFiles?: (files: File[]) => void;
  /** Allow sending with no text — when files are attached, say. */
  canSendEmpty?: boolean;
  /**
   * The conversation takes a message while it is busy (`canSendMessage`): Send
   * stands beside Stop, and Enter on a draft sends it. Without this a draft
   * typed mid-turn stays in the box.
   */
  sendsWhileBusy?: boolean;
}) {
  const [dropActive, setDropActive] = useState(false);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  // Dense opens on one line beside the send chip, so it grows with what is
  // typed (up to DENSE_MAX_INPUT_PX) instead of scrolling a single line — and
  // shrinks back when a send clears it.
  useEffect(() => {
    const input = inputRef.current;
    if (!dense || !input) return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, DENSE_MAX_INPUT_PX)}px`;
  }, [dense, value]);
  const canStop = Boolean(isSending && onStop) && !isStopping && !disabled;
  const canSend = (value.trim().length > 0 || canSendEmpty) && (!isSending || sendsWhileBusy) && !disabled;
  const showStop = Boolean(isSending && onStop);
  // Round icon-only is fine for Send; Stop must read as Stop — a square swap
  // on the same accent chip is too easy to miss mid-stream.
  const iconSend = iconOnlySend ?? variant === "dock";
  const roundSend = iconSend && !showStop;

  const submit = () => {
    // `/stop`, `/queue`, `/help` and friends must work while a turn is in
    // flight — gate the ordinary send on canSend, not the command path.
    if (commands?.submit()) return;
    if (!canSend) return;
    onSubmit();
  };

  const stop = () => {
    if (!canStop || !onStop) return;
    onStop();
  };

  return (
    <div
      className={[
        "lg-chat-composer-wrap",
        `lg-chat-composer-wrap--${variant}`,
        dense ? "lg-chat-composer-wrap--dense" : "",
        "studio-chat-composer-wrap",
      ]
        .filter((name) => name !== "")
        .join(" ")}
    >
      {commands ? <ComposerStrip commands={commands} /> : null}
      {/*
        ux-ok: the drop path below is paired with a keyboard-reachable picker —
        ComposerAttachButton (client/src/components/chat/ComposerAttachments.tsx),
        rendered in the toolbar under this same `onFiles` gate, which owns the
        hidden file input and calls the same onFiles a drop calls. Rule 7
        cannot see it: ts_ux_states_check.cjs:793 tests /type\s*=\s*["']file["']/
        against this file's own text, so an imported component is invisible to
        it. The input is deliberately NOT duplicated here.
      */}
      <div
        className={["lg-chat-composer", dropActive ? "lg-chat-composer--drop" : ""]
          .filter(Boolean)
          .join(" ")}
        onDragOver={
          onFiles
            ? (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                setDropActive(true);
              }
            : undefined
        }
        onDragLeave={onFiles ? () => setDropActive(false) : undefined}
        onDrop={
          onFiles
            ? (e) => {
                setDropActive(false);
                const files = Array.from(e.dataTransfer.files);
                if (!files.length) return;
                e.preventDefault();
                onFiles(files);
              }
            : undefined
        }
      >
        {accessory}
        <div className="lg-composer-commands">
          {commands ? (
            <ComposerCommandMenu
              items={commands.items}
              activeIndex={commands.activeIndex}
              triggerKind={commands.triggerKind}
              anchorRef={commands.inputRef}
              onHover={commands.setActiveIndex}
              onPick={commands.accept}
            />
          ) : null}
          <Textarea
            aria-label="Message"
            ref={(element) => {
              inputRef.current = element;
              if (commands) commands.inputRef.current = element;
            }}
            className="lg-chat-composer-input"
            value={value}
            onChange={(e) =>
              commands ? commands.handleChange(e.target.value, e.target) : onChange(e.target.value)
            }
            onBlur={() => commands?.close()}
            onPaste={
              onFiles
                ? (e) => {
                    // Only files; pasted text keeps the textarea's own handling.
                    const files = Array.from(e.clipboardData.files);
                    if (!files.length) return;
                    e.preventDefault();
                    onFiles(files);
                  }
                : undefined
            }
            placeholder={placeholder}
            disabled={disabled}
            rows={variant === "dock" || dense ? 1 : 2}
            onKeyDown={(e) => {
              // The menu owns Enter, Tab and the arrows while it is open, so a
              // completion is accepted rather than sent as a half-typed draft.
              if (commands?.handleKeyDown(e)) return;
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                if (value.trim().startsWith("/") && commands?.submit()) return;
                if (showStop && !canSend) {
                  // Enter aborts the turn only on an empty draft. The textarea
                  // stays live mid-turn so `/stop` can be typed at all, which
                  // newly exposes this path to someone typing their next
                  // message while the agent works — and killing the run is not
                  // what they pressed Enter for. The Stop button is still one
                  // click away, and `/stop` still works with text in the box.
                  if (!value.trim()) stop();
                  return;
                }
                submit();
              }
            }}
          />
        </div>
        <div className="lg-chat-composer-toolbar">
          {/* Ahead of the send control in tab order, and gated on the same prop
              the drop path is, so no caller can wire a drop with no picker. */}
          {onFiles ? <ComposerAttachButton onFiles={onFiles} disabled={disabled} /> : null}
          {toolbar}
          <div className="lg-chat-composer-spacer" />
          {showShortcut && !showStop ? (
            <span className="lg-chat-composer-shortcut" aria-hidden>
              ⌘J
            </span>
          ) : null}
          {showStop && sendsWhileBusy ? (
            <Button
              variant="plain"
              className={joinClasses(
                "lg-chat-composer-send send-leaf",
                !iconSend && "lg-chat-composer-send--labeled",
              )}
              disabled={!canSend}
              onClick={submit}
              aria-label={sendLabel}
            >
              {iconSend ? null : sendLabel}
              <SendIcon />
            </Button>
          ) : null}
          <Button
            variant="plain"
            className={[
              "lg-chat-composer-send",
              "studio-chat-composer-send",
              showStop ? "" : "send-leaf",
              roundSend ? "" : "lg-chat-composer-send--labeled",
              showStop ? "lg-chat-composer-send--stop" : "",
            ]
              .filter(Boolean)
              .join(" ")}
            disabled={showStop ? !canStop : !canSend}
            onClick={showStop ? stop : submit}
            aria-label={
              roundSend
                ? isSending
                  ? sendingLabel
                  : sendLabel
                : showStop
                  ? isStopping
                    ? "Stopping…"
                    : stopLabel
                  : undefined
            }
          >
            {roundSend
              ? null
              : showStop
                ? isStopping
                  ? "Stopping…"
                  : stopLabel
                : isSending
                  ? sendingLabel
                  : sendLabel}
            {showStop ? (
              <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
                <rect x="6" y="6" width="12" height="12" rx="1.5" />
              </svg>
            ) : (
              <SendIcon />
            )}
          </Button>
        </div>
        {error ? <div className="lg-chat-composer-error studio-chat-composer-error">{error}</div> : null}
      </div>
    </div>
  );
}
