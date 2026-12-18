// The conversation shapes, split out of `types.ts`.
//
// Every Baxter rail — ticket triage, branch triage, Home — speaks these, and
// they were the block of `types.ts` that grew whenever a chat surface gained a
// field. Re-exported from `types.ts`, so importers are unaffected.

import type { ChatBranch, ChatFocus, FeatureLoop } from "./chatWorkbenchTypes";
import type { DriveWake } from "./driveTypes";
import type { ChatPart } from "../components/chat/primitives/types";
import type { TicketReviewKit } from "./reviewApi";
import type { TicketState, WorkspaceRuntimeSettings } from "./types";

export interface AgentQuestionOption {
  label: string;
  description?: string;
}

export interface AgentQuestion {
  question: string;
  header?: string;
  multiSelect?: boolean;
  options: AgentQuestionOption[];
}

/**
 * What an agent did about a step it could not finish, handed over with the
 * block rather than described in it.
 *
 * `tier` is a ladder the agent works down: it ran the thing itself
 * (`agent_attempted`), it committed a script the control plane can run
 * (`one_click`), or a person has to be present (`manual`).
 */
export interface PreparedAction {
  tier: "agent_attempted" | "one_click" | "manual";
  attempted: string;
  prepared: string;
  command: string;
  script_path: string;
  captures: string[];
}

/** Kinds of card the reference survey files (`SurveyCardKind` on the server). */
export type SurveyCardKind =
  | "admission"
  | "clone_failed"
  | "licence_refused"
  | "licence_disagreement"
  | "pass_abandoned"
  | "pass_not_queued"
  | "no_carrier_parent"
  | "discovery_not_queued"
  | "write_did_not_land";

/** What the inbox needs to offer a survey card's own actions (`card_view.py`). */
export interface SurveyCard {
  kind: SurveyCardKind;
  /** null for a workspace-wide card, or a source since deleted. */
  source_id: string | null;
  source_name: string;
  /** "Retry now" applies to this card and its source still exists. */
  retryable: boolean;
  /** Why "Retry now" cannot start at the moment; "" when it can or does not apply. */
  retry_held: string;
}

/** Server ExitActionResolutionMode — never `approve_or_reject`. */
export type ExitActionResolutionMode = "approve" | "recheck";

/** Server ApprovalResolutionAction — what the operator may click on a gate. */
/** How a gate can be answered — what `allowed_actions` lists. */
export type GateResolutionAction = "approve" | "recheck" | "reject";

/** Every resolve action; `ignore` closes any card with a reason, deciding nothing. */
export type ApprovalResolutionAction = GateResolutionAction | "ignore";

/** What ignoring a pending approval does to whatever waits on it (server-decided). */
export type IgnoreEffect = "none" | "denies_agent" | "declines_stage";

export type ExitActionRequirement =
  | { kind: "runtime_capability"; capability_id: string }
  | { kind: "credential"; credential_key: string }
  | { kind: "authority"; authority_scope: string }
  | { kind: "operator_judgment"; decision_prompt: string };

/** One unresolved exit action on a workflow-gate ApprovalView. */
export interface HumanRequiredExitAction {
  action_key: string;
  action_label: string;
  action_description?: string;
  requirement: ExitActionRequirement;
  reason_code: string;
  reason: string;
  resolution_mode: ExitActionResolutionMode;
}

export interface Approval {
  id: string;
  title: string;
  level: string;
  workspace_slug: string;
  stage_key: string;
  stage_name: string;
  impact: string;
  checklist?: string[];
  /**
   * A workflow gate's review kit: what the stage before it captured for the
   * person signing. When it has steps, `checklist` is those steps.
   */
  review_kit?: TicketReviewKit | null;
  route_options?: { key: string; name: string }[];
  ticket_id: string;
  ticket_external_id: string;
  kind:
    | "workflow_gate"
    | "cli_permission"
    | "cli_question"
    | "human_action"
    | "rework_pause"
    | "stage_park"
    /** A stage blocked on a choice only a person should make; asked with options (749). */
    | "block_decision"
    /** A workflow agent's question it carried on past with a default (2710). */
    | "operator_question";
  /** Present on `human_action`: what the agent prepared before handing over. */
  prepared_action?: PreparedAction | null;
  /** Set on a card the reference survey filed. */
  survey_card?: SurveyCard | null;
  /** Approve and Reject would only close this card: nothing acts on either. */
  close_only?: boolean;
  /** Ignore is this card's one answer (a stopped merge-queue entry): no other button. */
  ignore_only?: boolean;
  /** A publish card: Approve and Reject are refused until the base holds the work, which closes it; Dismiss always works. */
  self_closing?: boolean;
  /** A merge-queue stopped card whose PR later merged through the queue. */
  merged_later?: boolean;
  status?: string;
  run_id: string;
  tool_name: string;
  tool_input_json: string;
  cli_adapter: string;
  questions?: AgentQuestion[];
  resolved_answers?: Record<string, string | string[]> | null;
  created_at?: string;
  resolved_at?: string;
  /** Unresolved exit actions only — agent-executable actions never appear here. */
  human_required_actions?: HumanRequiredExitAction[];
  /** Server-enforced resolution affordances for this gate. */
  allowed_actions?: GateResolutionAction[];
  /** The state of the ticket the card sits on; "" for a workspace-scoped card. */
  ticket_state?: TicketState | "";
  ignore_effect?: IgnoreEffect;
}

/** One decided approval, from `/api/inbox/approvals/history` — newest first. */
export interface ApprovalHistoryItem {
  id: string;
  title: string;
  kind: Approval["kind"];
  stage_key: string;
  stage_name: string;
  status: "approved" | "rejected" | "ignored";
  /** "automation" for an auto_approve run's own sign-off; "" for a person; "operator_relay" for an agent passing on their words. */
  resolved_by: string;
  resolved_at: string;
  ticket_id: string;
  ticket_external_id: string;
  /** Mirrors `RelayRecord`: present when an agent answered with the operator's words. */
  relay?: ApprovalRelay | null;
  /** A merge-queue stopped card whose PR later merged through the queue. */
  merged_later?: boolean;
  /** `response_json.ignored_reason`: why it was closed, "" when no reason is readable. */
  closed_reason: string;
}

/** The operator's words an agent answered an inbox item with (`services/operator_relay_record.py`). */
export interface ApprovalRelay {
  operator_words: string;
  /** Found in one of their Loregarden chat messages, or recorded as given from elsewhere. */
  source: "loregarden_chat" | "outside_loregarden";
  relayed_by: string;
  message_id: string;
}

/** A file uploaded with a Home chat turn. Text is inlined for the agent; images go by path. */
export interface ChatAttachment {
  id: string;
  name: string;
  mime: string;
  size: number;
  kind: "text" | "image";
}

export interface TriageMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  /** Resolved at write time and stored, so cards survive a reload. */
  parts?: ChatPart[];
  /** Home chat user turns only; absent on every other surface. */
  attachments?: ChatAttachment[];
  created_at: string;
  /** Home chat: sent while a turn was running; it starts when that turn ends. */
  queued?: boolean;
  /** Set on a reply Drive woke the thread for; the thread draws it as an activity row. */
  wake?: DriveWake | null;
}

/** One Home Baxter conversation, as the archive lists it. */
export interface BaxterChatSessionSummary {
  id: string;
  title: string;
  message_count: number;
  preview: string;
  created_at: string;
  updated_at: string;
}

export type BaxterChatThreadMode = "general" | "research";

export interface BaxterChatSnapshot {
  id: string;
  workspace_id: string;
  /** `global` threads answer across every workspace (see `lib/chatScope`). */
  scope: "workspace" | "global";
  /** The initiative a global thread is focused on. */
  initiative_id: string | null;
  /** Whose checkout and runtime the turns use; a global thread borrows one. */
  host_workspace_slug: string | null;
  title: string;
  /** `research` threads search and read other projects and record what they find; they never edit code. */
  mode: BaxterChatThreadMode;
  /** The newest page of the thread, oldest of it first; older pages load on request. */
  messages: TriageMessage[];
  /**
   * Settled messages older than `messages`. Absent from a server that predates
   * paging, which sends the whole thread.
   */
  earlier_count?: number;
  /** Home-chat permission/question cards for the in-flight turn (also on the board). */
  pending_approvals?: Approval[];
  runtime: WorkspaceRuntimeSettings;
  /** What the selected adapter can do — same matrix for every chat surface. */
  adapter_capabilities?: AdapterCapabilities;
  chat_mode?: ChatMode;
  run_status: TriageRunStatus;
  active_turn_id: string | null;
  /** Outstanding background wait, when `run_status` is `waiting`. */
  wait?: ChatWait | null;
  /** The workspaces and initiatives the thread works across. */
  focus: ChatFocus;
  /** The thread's feature loop, or null when it runs none. */
  feature: FeatureLoop | null;
  /** The branch the thread's acting turns write to, or null before one has acted. */
  chat_branch: ChatBranch | null;
  created_at: string;
  updated_at: string;
}

/** One older page of a Baxter thread (`GET …/sessions/{id}/messages?before=`). */
export interface BaxterChatMessagePage {
  messages: TriageMessage[];
  /** Settled messages still older than this page. */
  earlier_count: number;
}

export type TriageRunStatus = "idle" | "running" | "awaiting_input" | "waiting";

/**
 * A registered chat wait, as snapshots publish it. Not an AgentRun status.
 */
export interface ChatWait {
  /** The wait's id: what its log is read by. */
  id: string;
  command: string;
  log_path: string;
  registered_at: string;
  deadline: string;
  /** Last line the waited child wrote; "" before it writes one. */
  log_line: string;
  /** The thread's ticket's landing in flight; null when none, or not a ticket chat. */
  landing: ChatWaitLanding | null;
}

/** A landing in flight on a wait's ticket. */
export interface ChatWaitLanding {
  /** Where it is, in one line. */
  summary: string;
  /** Tests through the running check, and its total, when the check reports them. */
  done: number | null;
  total: number | null;
}

/** What the resolved adapter can do. One matrix, shared by every chat surface. */
export interface AdapterCapabilities {
  adapter: string;
  permission_bridge: boolean;
  inbox_approvals: boolean;
  plan_execute: boolean;
  /** Has a write path, but only reaches it with permission bypass on. */
  requires_permission_bypass?: boolean;
  stream_thinking: boolean;
  steer: boolean;
}

/**
 * Whether a chat turn will be able to act, or can only answer.
 *
 * Resolved server-side from the adapter's capabilities. A surface may still
 * drop an individual turn to "advisory" for reasons the snapshot cannot know.
 */
export type ChatIntent = "advisory" | "execute";

/** Whether the next turn on this rail can change anything. */
export type ChatModeName = "act" | "advisory";

/**
 * Why a rail cannot act. One member per real cause — see `services/chat_mode`.
 *
 * `aside_observer`, `surface_is_read_only` and `stage_run_in_flight` are not
 * faults: the rail answers read-only on purpose (the last only until the
 * ticket's running stage finishes), and the UI labels them rather than offering
 * a fix.
 */
export type ChatAdvisoryCause =
  | "adapter_cannot_execute"
  | "adapter_needs_permission_bypass"
  | "branch_not_checked_out"
  | "no_run_for_approvals"
  | "surface_is_read_only"
  | "aside_observer"
  | "stage_run_in_flight"
  | "research_thread"
  | "adapter_cannot_research";

/**
 * The mode of the rail's next turn, with the reason and the way out.
 *
 * Resolved by the same server function the turn itself uses, so the badge
 * cannot promise something the turn will not do.
 */
export interface ChatMode {
  mode: ChatModeName;
  cause: ChatAdvisoryCause | null;
  reason: string;
  advice: string;
  /** Whether the operator can clear this themselves. */
  remediable: boolean;
}

export interface TriageSnapshot {
  pending_approvals: Approval[];
  recent_approvals: Approval[];
  messages: TriageMessage[];
  runtime: WorkspaceRuntimeSettings;
  adapter_capabilities?: AdapterCapabilities;
  chat_intent?: ChatIntent;
  chat_mode?: ChatMode;
  run_status: TriageRunStatus;
  active_run_id: string | null;
  /** Outstanding background wait, when `run_status` is `waiting`. */
  wait?: ChatWait | null;
}

export interface TriageSendResult {
  user_message: TriageMessage;
  /** Null when the message was kept for the running turn (`status: "kept"`). */
  run_id: string | null;
  status: "queued" | "kept";
}
