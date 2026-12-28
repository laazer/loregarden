import type { ChatMessageView } from "../components/chat/chatUtils";
import type { ChatMode } from "../api/client";
import type { ChatWait } from "./chatWait";

export type ChatSessionKind =
  | "ticket-triage"
  | "branch-triage"
  | "baxter-home"
  | "initiative-planner";

/**
 * One conversation, however it is transported.
 *
 * The four chat surfaces already render through the same components and speak
 * the same `ChatMessageView`. What they did not share was a description of the
 * conversation itself, so anything wanting to bind to "whichever chat this
 * screen is showing" had to know which of the four it was talking to.
 *
 * Every field here is one all the real surfaces already had. Nothing is
 * included on the strength of what the dock might want later — a field with no
 * current implementation is a guess, and guesses in an interface are paid for
 * by every implementer.
 */
/** Older history a paged conversation has not loaded yet, and the way to load it. */
export interface ChatEarlierHistory {
  /** Settled messages older than the oldest loaded one. */
  count: number;
  /** A page is on its way. */
  loading: boolean;
  /** Fetch the page before the oldest loaded message; a failure toasts. */
  load: () => void;
}

export interface ChatSession {
  kind: ChatSessionKind;
  /** Stable identity of the bound conversation: ticket id, or slug+branch. */
  id: string;
  messages: ChatMessageView[];
  /**
   * Server-derived, never promise-derived. A turn outlives the request that
   * started it, so a dropped connection or a reload must not strand the
   * composer with a stuck spinner or a falsely idle one.
   */
  isBusy: boolean;
  /**
   * This client's own send is on its way and the server has not answered it.
   * Part of `isBusy`, and named apart from it because it is the one kind of
   * busy a second message cannot be sent into: the thread it would join may
   * not exist yet.
   */
  isSending?: boolean;
  /**
   * The turn in flight, or null when nothing is running.
   *
   * Server-derived like `isBusy`, and for the same reason. Every surface
   * already publishes it — as `active_turn_id`, or `active_run_id` where the
   * run *is* the turn — so a consumer wanting to watch that turn's reasoning
   * asks the session rather than working out which snapshot field to read.
   */
  activeTurnId: string | null;
  /**
   * Whether this conversation can act, or can only answer.
   *
   * Server-resolved from the adapter behind the rail, and published by all
   * three surfaces. It reads as a property of the screen but is not: two
   * tickets in different workspaces can have the same panel and different
   * answers, and nothing in the transcript distinguishes them until a turn is
   * asked for something it silently cannot do.
   */
  canAct: boolean;
  /**
   * Why this rail is in the mode it is, and what would change it.
   *
   * Undefined only for a snapshot that predates the field. `canAct` remains the
   * boolean the UI branches on; this carries what to *say* about it.
   */
  chatMode?: ChatMode;
  /**
   * Set by a surface that loads its thread a page at a time, while older pages
   * remain on the server. Absent where the whole thread always arrives.
   */
  earlierHistory?: ChatEarlierHistory;
  /** First load only — distinct from `isBusy`, which means the agent is working. */
  isLoading: boolean;
  /** Last send failure, already formatted for display, or null. */
  error: string | null;
  /**
   * The conversation itself could not be loaded — a different thing from a
   * send that failed, and shown differently: one means "this chat is
   * unavailable", the other means "your message did not go".
   */
  loadError: boolean;
  /** Resolves once the turn is accepted; rejects if the send failed. */
  send: (content: string, options?: ChatSendOptions) => Promise<unknown>;
  /**
   * The server keeps a message sent mid-turn and starts it when the turn ends
   * (`queueIfBusy`). Home, ticket triage and branch triage: every surface a
   * turn can start on unprompted (`chat_queue.EXEMPT_SURFACES` says why the
   * studio and the planner do not need it).
   */
  queuesWhileBusy?: boolean;
  /**
   * Stop the in-flight turn. Settles the pending row so the composer unlocks.
   *
   * Required, and that is the point. This was optional, and the two surfaces
   * that quietly declined to implement it — branch triage and ticket triage —
   * spent months with no way out of a hung turn: `AppActionBar` simply renders
   * no control when a session omits one, so nothing ever failed and nothing
   * ever said so. A required field means the next surface cannot ship without
   * answering the question.
   *
   * Every surface settles its own pending row; what differs is only where that
   * row lives, and whether there is an `AgentRun` behind it to cancel as well.
   */
  stop: () => Promise<unknown>;
  isStopping: boolean;
  /**
   * Snapshot `run_status`. `waiting` is busy (Stop stays) but is not an
   * in-flight turn: the operator's message starts one at once — see
   * `isTurnInFlight`.
   */
  runStatus?: string | null;
  /** Outstanding background wait, when `runStatus` is `waiting`. */
  wait?: ChatWait | null;
}

export interface ChatSendOptions {
  /** Approve the agent's tool calls without prompting for this turn. */
  autoApprove?: boolean;
  /**
   * A skill to put in front of this turn, picked from the composer's `/` menu.
   *
   * Only the Home Baxter thread carries one today; the other surfaces ignore
   * it, which is why their composers do not offer skills in the first place.
   */
  skill?: string;
  /**
   * Files to upload with this turn. Home Baxter only, for the same reason as
   * `skill`: the other threads have no attachments endpoint.
   */
  files?: File[];
  /**
   * The assistant message whose question card this turn answers. The server
   * refuses the turn when that card is already answered, so a second click or
   * a second tab cannot answer the same question twice.
   */
  answersQuestion?: string;
  /**
   * While a turn is running, have the server keep this message and start it
   * when that turn ends, rather than refuse it. Only where `queuesWhileBusy`.
   */
  queueIfBusy?: boolean;
}

/**
 * Whether a run status means the agent is still working.
 *
 * All three session owners derived this identically from their own snapshot;
 * stating it once keeps "busy" from drifting between surfaces.
 */
export function isRunStatusBusy(runStatus: string | undefined | null): boolean {
  return runStatus ? runStatus !== "idle" : false;
}

/**
 * Whether a run status means the agent is in an in-flight turn.
 *
 * Waiting and awaiting_input are busy, but they are not thinking: no walker,
 * no "looking…" line, no rocking Baxter head.
 */
export function isChatThinking(runStatus: string | undefined | null): boolean {
  return runStatus === "running";
}

/** Why a draft with files stays put mid-turn: the server keeps text only (`chat_queue`). */
export const FILES_CANNOT_QUEUE = "Files cannot wait for the running turn. Remove them, or send when Baxter finishes.";

/** What the send rules below read off a session. */
type SendState = Pick<ChatSession, "isBusy" | "isSending" | "runStatus" | "queuesWhileBusy">;

/**
 * Whether a turn holds the thread, so a new one cannot start until it ends.
 *
 * A background wait does not: the server starts the operator's turn beside it
 * and holds the wait until that turn ends. Reading a wait as a turn locked a
 * Drive thread's composer for as long as its poller ran (2026-12-22).
 */
export function isTurnInFlight(session: SendState): boolean {
  return session.isBusy && (Boolean(session.isSending) || session.runStatus !== "waiting");
}

/**
 * Whether a typed message can go now: into an idle or waiting thread as a turn,
 * or into a running one for the server to keep until that turn ends.
 */
export function canSendMessage(session: SendState): boolean {
  if (!session.isBusy) return true;
  return !session.isSending && isRunStatusBusy(session.runStatus) && Boolean(session.queuesWhileBusy);
}

/**
 * Walker / "working…" chrome: a busy thread that is not a wait or an operator ask.
 *
 * `isBusy` covers the POST gap before `run_status` flips to `running`; waiting
 * and awaiting_input stay excluded the way Home already excluded the latter.
 */
export function showsChatWalker(
  isBusy: boolean,
  runStatus: string | undefined | null,
): boolean {
  if (isChatThinking(runStatus)) return true;
  return isBusy && runStatus !== "waiting" && runStatus !== "awaiting_input";
}

/**
 * Send a card's answer into `session`, or reject with the reason it cannot go.
 *
 * The composer's own send quietly does nothing while the agent is working,
 * which is right for a text box (its draft stays put). A card that did the
 * same would flip to "sent" over an answer that never left, so every refusal
 * here is a rejection the card turns into a toast and keeps its options for.
 *
 * Where the server can hold a message (`queuesWhileBusy`), a busy thread is no
 * refusal: the answer is kept and starts when the turn ends, and the thread
 * shows it as queued. A Drive thread is busy nearly all the time, and refusing
 * there left the operator no way to answer at all (2026-12-15).
 */
export function sendCardAnswer(
  session: Pick<ChatSession, "isBusy" | "loadError" | "send" | "queuesWhileBusy"> | null | undefined,
  content: string,
  answersQuestion: string | undefined,
  { agentName, blocked }: { agentName: string; blocked?: string | null },
): Promise<unknown> {
  if (!session || session.loadError) {
    return Promise.reject(
      new Error("This conversation could not be loaded, so the answer was not sent. Reload and try again."),
    );
  }
  if (blocked) return Promise.reject(new Error(blocked));
  if (session.isBusy && session.queuesWhileBusy) {
    return session.send(content, { autoApprove: false, answersQuestion, queueIfBusy: true });
  }
  if (session.isBusy) {
    return Promise.reject(
      new Error(`${agentName} is still working on this conversation. Wait for the reply, then answer.`),
    );
  }
  return session.send(content, { autoApprove: false, answersQuestion });
}
