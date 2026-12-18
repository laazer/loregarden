import { laterUserReplies, type ChatMessageView } from "./chatUtils";
import { agentPlanPartKey, supersededAgentPlanKeys } from "./primitives/agentPlan";
import type { ChatPart, LaterUserReply, UnknownPart } from "./primitives/types";

/** One card an assistant turn sent, as the side card lists it. */
export interface PrimitiveHistoryEntry {
  /** `${messageId}:${index}` — stable across polls, unique in a thread. */
  key: string;
  messageId: string;
  part: ChatPart | UnknownPart;
  kind: string;
  label: string;
  /**
   * The first user message after the turn that sent this card, or null.
   *
   * Carried on the entry rather than left to the panel: the panel is handed
   * entries, not messages, so without this it cannot know — and a `qa` card it
   * renders without it goes back to asking a question the operator already
   * answered, which is the same lie in the other half of the screen.
   */
  laterUserReply: LaterUserReply | null;
}

/** Prose and reasoning are the turn itself, not a card it produced. */
const NOT_A_CARD = new Set(["text", "thinking"]);

const KIND_LABELS: Record<string, string> = {
  ticket: "Ticket",
  ticket_workflow: "Ticket workflow",
  ticket_criteria: "Ticket criteria",
  ticket_done: "Ticket done check",
  parent_ticket: "Parent ticket",
  ticket_list: "Ticket list",
  status_column: "Status column",
  kanban: "Board",
  filterable_kanban: "Board",
  agent: "Agent",
  workflow: "Workflow",
  gate: "Gate",
  terminal: "Terminal",
  edit: "Edit",
  calendar: "Calendar",
  calendar_event: "Event",
  workspace: "Workspace",
  todo_list: "Plan",
  branch_history: "Branch history",
  commit: "Commit",
  qa: "Question",
  operator_question: "Agent question",
  btw: "Aside",
  giphy: "GIF",
  review_shots: "Screenshots",
  research_candidates: "Research",
  research_claim: "Research claim",
  research_project: "Research project",
  research_diff: "Research changes",
  pr_cycle: "PR cycle",
  ticket_plan: "Ticket plan",
};

export function primitiveKindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind.replace(/_/g, " ");
}

function stringField(part: ChatPart | UnknownPart, field: string): string {
  const value = (part as unknown as Record<string, unknown>)[field];
  return typeof value === "string" ? value.trim() : "";
}

function isEmptyQuestion(part: ChatPart | UnknownPart): boolean {
  return part.primitive === "qa" && !((part as { items?: unknown[] }).items ?? []).length;
}

/** What a question card asks: its prompt, else its first question. */
function firstQuestion(part: ChatPart | UnknownPart): string {
  if (part.primitive !== "qa") return "";
  const items = (part as { items?: { question?: unknown }[] }).items ?? [];
  const question = items[0]?.question;
  return typeof question === "string" ? question.trim() : "";
}

/** What a screenshots card shows: its first caption, never the ticket id it is filed under. */
function firstCaption(part: ChatPart | UnknownPart): string {
  if (part.primitive !== "review_shots") return "";
  const shots = (part as { shots?: { caption?: unknown }[] }).shots ?? [];
  const caption = Array.isArray(shots) ? shots[0]?.caption : undefined;
  return typeof caption === "string" ? caption.trim() : "";
}

/**
 * The most specific name a card carries, falling back to its kind. A question
 * or an aside is named by what it asks, never by the ticket id it carries.
 */
export function primitiveLabel(part: ChatPart | UnknownPart): string {
  return (
    stringField(part, "title") ||
    stringField(part, "question") ||
    stringField(part, "prompt") ||
    firstQuestion(part) ||
    firstCaption(part) ||
    stringField(part, "ticket_id") ||
    stringField(part, "slug") ||
    stringField(part, "workflow_slug") ||
    stringField(part, "path") ||
    primitiveKindLabel(part.primitive)
  );
}

/**
 * Every card in the thread, newest first.
 *
 * A plan re-emitted later replaces its earlier card in the thread, so the
 * replaced copies are left out here too — the list names what the thread shows.
 * So is a question card that asks nothing: the server has rejected those since
 * September 2026, and the rows stored before then made nothing to list.
 */
export function primitiveHistory(messages: ChatMessageView[]): PrimitiveHistoryEntry[] {
  const superseded = supersededAgentPlanKeys(messages);
  // Computed over the messages, before user turns are dropped and the list is
  // reversed: an entry alone cannot tell what followed it.
  const replies = laterUserReplies(messages);
  const entries: PrimitiveHistoryEntry[] = [];
  for (const message of messages) {
    if (message.role === "user") continue;
    (message.parts ?? []).forEach((part, index) => {
      if (NOT_A_CARD.has(part.primitive)) return;
      if (superseded.has(agentPlanPartKey(message.id, index))) return;
      if (isEmptyQuestion(part)) return;
      entries.push({
        key: `${message.id}:${index}`,
        messageId: message.id,
        part,
        kind: part.primitive,
        label: primitiveLabel(part),
        laterUserReply: replies.get(message.id) ?? null,
      });
    });
  }
  return entries.reverse();
}
