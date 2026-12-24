/** Chat UI primitives — TS mirror of server chat_primitives.py (v1). */

export const CHAT_PRIMITIVES_VERSION = 1;

export type PrimitiveKind =
  | "text"
  | "thinking"
  | "ticket"
  | "ticket_workflow"
  | "ticket_criteria"
  | "ticket_done"
  | "parent_ticket"
  | "ticket_list"
  | "status_column"
  | "kanban"
  | "filterable_kanban"
  | "agent"
  | "workflow"
  | "gate"
  | "operator_question"
  | "terminal"
  | "edit"
  | "calendar"
  | "calendar_event"
  | "workspace"
  | "todo_list"
  | "branch_history"
  | "commit"
  | "qa"
  | "btw"
  | "giphy"
  | "review_shots"
  | "research_candidates"
  | "research_claim"
  | "research_project"
  | "research_diff"
  | "pr_cycle"
  | "ticket_plan";

export interface TextPart {
  primitive: "text";
  content: string;
}

export interface ThinkingPart {
  primitive: "thinking";
  content: string;
  collapsed?: boolean;
}

export interface TicketPart {
  primitive: "ticket";
  ticket_id: string;
  title?: string | null;
}

export interface TicketWorkflowPart {
  primitive: "ticket_workflow";
  ticket_id: string;
  title?: string | null;
}

/** A ticket's criteria and how each was answered for: the page's Criteria card, inline. */
export interface TicketCriteriaPart {
  primitive: "ticket_criteria";
  ticket_id: string;
  title?: string | null;
}

/** Whether a ticket is finished (on main, every criterion answered for): the Finish card's body, inline. */
export interface TicketDonePart {
  primitive: "ticket_done";
  ticket_id: string;
  title?: string | null;
}

export interface ParentTicketPart {
  primitive: "parent_ticket";
  ticket_id: string;
  title?: string | null;
}

export interface TicketListPart {
  primitive: "ticket_list";
  ticket_ids?: string[];
  parent_ticket_id?: string | null;
  /**
   * Narrow the whole-tree fallback to one workspace.
   *
   * Only the fallback: a parent names its own children, so a parent and a
   * workspace together would be a filter that can only remove rows the parent
   * already chose. See `StatusColumnPart.workspace_slug`.
   */
  workspace_slug?: string | null;
  title?: string | null;
}

export interface StatusColumnPart {
  primitive: "status_column";
  status: string;
  ticket_ids?: string[];
  /**
   * Draw only this workspace's tickets. Absent or empty means every workspace,
   * which is what a board with no ids has always shown.
   *
   * Ignored when `ticket_ids` names tickets: an explicit list is explicit, and
   * silently dropping a named ticket because it lives elsewhere would be a
   * board that disagrees with the card that asked for it.
   */
  workspace_slug?: string | null;
  title?: string | null;
}

export interface KanbanPart {
  primitive: "kanban";
  ticket_ids?: string[];
  statuses?: string[];
  /** See `StatusColumnPart.workspace_slug`. */
  workspace_slug?: string | null;
  title?: string | null;
}

export interface FilterableKanbanPart {
  primitive: "filterable_kanban";
  ticket_ids?: string[];
  statuses?: string[];
  filters?: string[];
  /** See `StatusColumnPart.workspace_slug`. */
  workspace_slug?: string | null;
  title?: string | null;
}

export interface AgentPart {
  primitive: "agent";
  agent_id?: string | null;
  slug?: string | null;
  draft?: Record<string, unknown> | null;
  title?: string | null;
}

export interface WorkflowPart {
  primitive: "workflow";
  workflow_slug?: string | null;
  draft?: Record<string, unknown> | null;
  title?: string | null;
}

export interface GatePart {
  primitive: "gate";
  ticket_id?: string | null;
  stage_key?: string | null;
  draft?: Record<string, unknown> | null;
  title?: string | null;
}

/** An agent's question, with the answer the operator gave in chat staged for their press. */
export interface OperatorQuestionPart {
  primitive: "operator_question";
  approval_id: string;
  ticket_id: string;
  answer?: string | null;
  title?: string | null;
}

export interface TerminalLine {
  kind?: "command" | "stdout" | "stderr" | "status";
  text: string;
}

export interface TerminalPart {
  primitive: "terminal";
  title?: string;
  lines?: TerminalLine[];
  cwd?: string | null;
}

export interface EditPart {
  primitive: "edit";
  target?: "agent" | "workflow" | "gate" | "terminal" | "text";
  target_id?: string | null;
  language?: string;
  content?: string;
  /** Baseline for a proposed-edit diff. When set, the card shows a reviewable diff. */
  original?: string | null;
  /** Display path used as the comment anchor and editor jump target. */
  path?: string | null;
  /** Workspace whose repo holds `path`; falls back to the current editor workspace. */
  workspace_slug?: string | null;
  title?: string | null;
}

export interface CalendarEventItem {
  id?: string | null;
  title: string;
  starts_at: string;
  ends_at?: string | null;
  /** `wake`: the day a parked ticket's dated wait wakes it (lg-living-map-3463). */
  kind?: "cron" | "scheduled" | "one_time" | "plan" | "run" | "wake";
  ticket_id?: string | null;
  description?: string | null;
}

export interface CalendarPart {
  primitive: "calendar";
  view?: "month" | "week" | "day";
  focus_date?: string | null;
  events?: CalendarEventItem[];
  title?: string | null;
}

export interface CalendarEventPart {
  primitive: "calendar_event";
  event: CalendarEventItem;
}

export interface WorkspacePart {
  primitive: "workspace";
  workspace_slug: string;
  title?: string | null;
}

export interface TodoItem {
  id: string;
  text: string;
  checked?: boolean;
}

export interface TodoListPart {
  primitive: "todo_list";
  owner?: "agent" | "user";
  items?: TodoItem[];
  title?: string | null;
  /** Identity of an agent execution plan across turns; see `agentPlan.ts`. */
  plan_id?: string | null;
}

export interface BranchHistoryPart {
  primitive: "branch_history";
  workspace_slug: string;
  branch: string;
  limit?: number;
  title?: string | null;
}

export interface CommitPart {
  primitive: "commit";
  workspace_slug: string;
  sha: string;
  branch?: string | null;
  title?: string | null;
}

/** One answer the operator can pick with a click instead of typing it. */
export interface QAOption {
  label: string;
  description?: string;
}

export interface QAItem {
  id: string;
  question: string;
  answer?: string;
  /** 2–4 choices; absent or empty is a free-text question. */
  options?: QAOption[];
  /** A free-text answer beside the options, for when none fits. */
  allow_other?: boolean;
}

/** Whether `item` is a choice (2–4 options) rather than a free-text question. */
export function isChoice(item: QAItem): boolean {
  return (item.options?.length ?? 0) >= 2;
}

/**
 * How a card sends the operator's reply into its conversation.
 *
 * Resolves once the turn is accepted and rejects when it is not, so a card can
 * hold its controls while the send is in flight and say so when it failed. A
 * host that cannot send returns nothing, which a card treats as accepted.
 */
export type PrimitiveSubmit = (content: string) => Promise<unknown> | void;

/** What a thread adds when it binds a card's reply to the message the card came in. */
export interface PrimitiveSubmitOptions {
  /** The assistant message holding the question this reply answers. */
  answersQuestion?: string;
}

/** A thread's sender: the card's reply plus which message it answers. */
export type ThreadPrimitiveSubmit = (
  content: string,
  options?: PrimitiveSubmitOptions,
) => Promise<unknown> | void;

/**
 * The first user message after a card's own message, as the thread sees it.
 *
 * Presence — not the text — is what settles a `qa` card: `living_map/records.py`
 * settles the Living Map on `any(later.role == USER …)`, so a reply that carried
 * no text is still a reply, and treating it as none would put the card back in
 * disagreement with the Map, which is the defect.
 */
export interface LaterUserReply {
  text: string;
}

export interface QAPart {
  primitive: "qa";
  items?: QAItem[];
  title?: string | null;
  prompt?: string | null;
  interactive?: boolean;
}

export interface BtwPart {
  primitive: "btw";
  exchange_id: string;
  ticket_id: string;
  question: string;
  answer?: string;
  /**
   * The run the aside was *about* — never who answered it. Every answer here is
   * an observer's reconstruction from that run's log; the working agent's own
   * reply to an escalated aside lands in its log, not on a card.
   */
  observed_run_id?: string | null;
  observed_agent_id?: string | null;
  observed_stage_key?: string | null;
  escalated?: boolean;
  /**
   * False renders the card from this part alone — no live lookup, no escalation.
   * For previews, whose `exchange_id` refers to no real aside.
   */
  interactive?: boolean;
  title?: string | null;
}

export interface GiphyPart {
  primitive: "giphy";
  giphy_id?: string | null;
  url?: string | null;
  alt?: string;
  title?: string | null;
  caption?: string | null;
}

/**
 * Stored screenshots, by capture id. Mirrors `ReviewShotsPart`: never a path
 * or URL, so the card can only show what was stored — a stage's evidence on a
 * ticket, or an image a chat turn stored for its thread. Exactly one owner.
 */
export interface ReviewShotsPart {
  primitive: "review_shots";
  /** The ticket's UUID, when a stage attached the captures as evidence. */
  ticket_id?: string | null;
  /** The chat session's id, when a chat turn stored them (`loregarden_attach_chat_image`). */
  chat_session_id?: string | null;
  shots: { capture_id: string; caption?: string }[];
  title?: string | null;
}

/** A research question's comparison table, read from the record by `question_id`. */
export interface ResearchCandidatesPart {
  primitive: "research_candidates";
  question_id: string;
  title?: string | null;
}

/** One project and one capability: the claim that stands, read by url + capability. */
export interface ResearchClaimPart {
  primitive: "research_claim";
  url: string;
  capability: string;
  title?: string | null;
}

/** Everything research knows about one project, read by url. */
export interface ResearchProjectPart {
  primitive: "research_project";
  url: string;
  title?: string | null;
}

/** What one run of a research question changed, read by question id. */
export interface ResearchDiffPart {
  primitive: "research_diff";
  question_id: string;
  /** The run it describes; absent for the latest. */
  run?: number | null;
  title?: string | null;
}

/** A branch's way to the base: pre-push, then PR checks, then the merge queue. */
export interface PrCyclePart {
  primitive: "pr_cycle";
  workspace_slug: string;
  branch: string;
  /** When the PR's head is not `branch`; otherwise the PR is found by branch. */
  pr_number?: number | null;
  /** Recorded by whoever saw the push finish; nothing can read it back later. */
  pre_push?: "passed" | "failed" | "unknown";
  /** The failing push's output, handed to the repair turn. */
  pre_push_detail?: string;
  title?: string | null;
}

/** A ticket tree Baxter proposed, for the operator to review and create, read by plan id. */
export interface TicketPlanPart {
  primitive: "ticket_plan";
  plan_id: string;
  title?: string | null;
}

export type ChatPart =
  | TextPart
  | ThinkingPart
  | TicketPart
  | TicketWorkflowPart
  | TicketCriteriaPart
  | TicketDonePart
  | ParentTicketPart
  | TicketListPart
  | StatusColumnPart
  | KanbanPart
  | FilterableKanbanPart
  | AgentPart
  | WorkflowPart
  | GatePart
  | OperatorQuestionPart
  | TerminalPart
  | EditPart
  | CalendarPart
  | CalendarEventPart
  | WorkspacePart
  | TodoListPart
  | BranchHistoryPart
  | CommitPart
  | QAPart
  | BtwPart
  | GiphyPart
  | ReviewShotsPart
  | ResearchCandidatesPart
  | ResearchClaimPart
  | ResearchProjectPart
  | ResearchDiffPart
  | PrCyclePart
  | TicketPlanPart;

export type UnknownPart = { primitive: string; [key: string]: unknown };

export function isChatPart(value: unknown): value is ChatPart {
  return (
    typeof value === "object" &&
    value !== null &&
    "primitive" in value &&
    typeof (value as { primitive: unknown }).primitive === "string"
  );
}
