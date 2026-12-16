import type { ChatMessageView } from "../components/chat/chatUtils";
import type { DriveView } from "./driveTypes";
import { request } from "./http";
import type {
  StartHold,
  TicketDetail,
  TicketState,
  WorkItemType,
  WorkspaceRuntimeSettings,
} from "./types";

/** A ticket an initiative view lists, tagged with the workspace it lives in. */
export interface InitiativeItem {
  id: string;
  external_id: string;
  title: string;
  state: TicketState;
  workspace_slug: string;
  work_item_type: WorkItemType;
}

/** A top-level ticket of an initiative — a milestone, a sprint's feature or bug,
 * or a member it tracks without parenting. */
export interface InitiativeMilestone extends InitiativeItem {
  /** Tracked by membership: it keeps its own parent, milestone and branch. */
  member: boolean;
  /** For a member, the milestone it lives under; "" when none, and for children. */
  home_milestone: string;
}

export type SuggestionKind = "theme" | "sprint";

/** Open work a suggestion may claim. */
export interface SuggestedItem extends InitiativeItem {
  /** The milestone a feature or bug would leave; blank for a milestone. */
  from_milestone: string;
  /** Open work items it carries, in the unit pace is measured in. */
  cost: number;
}

export interface InitiativeSuggestion {
  key: string;
  kind: SuggestionKind;
  title: string;
  description: string;
  rationale: string;
  items: SuggestedItem[];
  /** Milestones this takes every open feature and bug out of; they roll up as done. */
  empties: string[];
  /** A sprint's last day (`YYYY-MM-DD`); null for a theme. */
  target_date: string | null;
}

export interface InitiativeSuggestionSet {
  source: "heuristic" | "agent";
  suggestions: InitiativeSuggestion[];
  /** Open milestones without an initiative that no suggestion claimed. */
  ungrouped: SuggestedItem[];
  sprint: {
    days: number;
    /** Work items the measured pace finishes in `days`; null when nothing was measured. */
    capacity: number | null;
    /** Open work items already directly under an initiative, charged before this sprint. */
    committed: number;
    planned: number;
    basis: ForecastBasis;
  };
  /** What the agent proposed that could not be used. */
  warnings: string[];
  generated_at: string;
}

export interface InitiativeDraft {
  title: string;
  description: string;
  item_ids: string[];
  /** Set as the initiative's plan target. */
  target_date: string | null;
}

export interface CreatedInitiative {
  id: string;
  external_id: string;
  title: string;
  attached: number;
}

export interface InitiativeView {
  id: string;
  external_id: string;
  title: string;
  description: string;
  state: TicketState;
  priority: number;
  milestones: InitiativeMilestone[];
  /** `resolved` counts done and wont_do milestones — the rollup's own rule. */
  progress: { resolved: number; total: number };
  workspaces: string[];
  /** The initiative's own plan has its autopilot on. */
  autopilot: boolean;
  /** Running orchestrations anywhere the initiative covers. */
  agents_running: number;
  /** The tickets those runs work, longest-running first, each once. */
  active_tickets: AutopilotTicketRef[];
}

export type ScheduleMode = "fixed" | "rolling" | "pace";
export type ScheduleStatus = "done" | "on_track" | "behind" | "late" | "unscheduled" | "no_forecast" | "paced";
export type ForecastBasis =
  | "initiative_throughput"
  | "workspace_throughput"
  | "agent_time"
  | "none";

/** Dates are ISO `YYYY-MM-DD` strings, as the API sends them. */
export interface MilestoneSchedule {
  id: string;
  external_id: string;
  title: string;
  state: TicketState;
  workspace_slug: string;
  work_item_type: WorkItemType;
  /** A member the initiative tracks, rather than a child it parents. */
  member: boolean;
  plan_order: number;
  target_date: string | null;
  /** When its last open item lands, scheduled through the dependency graph. */
  forecast_date: string | null;
  /** Target in a fixed plan, forecast in a rolling one. */
  planned_date: string | null;
  /** Forecast minus target in days; positive is late. */
  drift_days: number | null;
  status: ScheduleStatus;
  basis: ForecastBasis;
  remaining: number;
  total: number;
  /** Open items by graph status. */
  counts: Partial<Record<NodeStatus, number>>;
  /** Items priced at the plan's median because nothing measured them. */
  assumed: number;
}

export type NodeStatus = "done" | "running" | "ready" | "waiting" | "needs_person" | "blocked";

/** One ticket in the plan's dependency graph. */
/**
 * What a Start-now ask did to one ticket.
 *
 * It replaced a `Record<string, string>` whose every refusal read "refused —
 * see the autopilot log": the reason the operator needs was built server-side
 * and thrown away before it reached them. `start_hold` is set only for a
 * not-runnable refusal, so the board can tell "nothing clears this from here"
 * (a prerequisite still running) from "this control clears it".
 */
export type StartWorkStatus = "queued" | "refused" | "not_ready" | "not_in_plan";

export interface StartWorkOutcome {
  status: StartWorkStatus;
  /** One sentence for the operator; the status alone does not name the cause. */
  detail: string;
  start_hold: StartHold | null;
}

export interface PlanNode {
  id: string;
  external_id: string;
  title: string;
  workspace_slug: string;
  state: TicketState;
  status: NodeStatus;
  lane: string;
  /** Null for a prerequisite outside the initiative. */
  milestone_id: string | null;
  step: number;
  deps: string[];
  waiting_on: string[];
  start: string | null;
  finish: string | null;
  duration_days: number | null;
  basis: ForecastBasis;
  assumed: boolean;
  critical: boolean;
  external: boolean;
}

export type AutopilotAction =
  | "enabled"
  | "disabled"
  | "dispatched"
  | "refused"
  | "paused"
  | "signed_off"
  | "held"
  | "released"
  | "retried"
  | "stopped"
  | "sweep"
  | "swept"
  | "sweep_end"
  | "idle";

/** Stop at a fixed instant ("run until 07:00"); spent once it fires. */
export interface DeadlineStop {
  kind: "deadline";
  /** ISO instant with a zone. */
  at: string;
}

/** Stop once it has been on this long, counted from each switch-on. */
export interface RunForStop {
  kind: "run_for";
  minutes: number;
}

/** What ends an autopilot run on its own. Spend-based kinds join this union later. */
export type AutopilotStop = DeadlineStop | RunForStop;

/** A weekly window: on when it opens, off when it closes (if it opened the run). */
export interface AutopilotWindow {
  /** Weekdays it opens on, 0 = Monday. */
  days: number[];
  /** Wall-clock "HH:MM" (the server answers "HH:MM:SS") in `timezone`; an end at or before the start closes the next day. */
  start: string;
  end: string;
  /** IANA zone, e.g. "Europe/Berlin". */
  timezone: string;
}

export interface AutopilotSchedule {
  /** Turn on once at this ISO instant; cleared once it has. */
  start_at?: string | null;
  window?: AutopilotWindow | null;
}

/** A change to the autopilot; omitted fields stay as they are. `stops: []` and `schedule: {}` clear. */
export interface AutopilotChange {
  enabled?: boolean;
  max_parallel?: number;
  stops?: AutopilotStop[];
  schedule?: AutopilotSchedule;
}

export interface AutopilotView {
  enabled: boolean;
  max_parallel: number;
  /** Why it stopped itself; blank when it has not. */
  paused_reason: string;
  in_flight: number;
  /** Ticket ids it would start next, in order. */
  next_up: string[];
  /** False on a sandbox server, where the loop never runs. */
  available: boolean;
  stops: AutopilotStop[];
  schedule: AutopilotSchedule;
  /** While on: when a time stop or its scheduled window ends it. */
  stops_at: string | null;
  /** While off: when its schedule next turns it on. */
  next_start: string | null;
  recent: {
    action: AutopilotAction;
    ticket_id: string | null;
    ticket_external_id: string | null;
    detail: string;
    created_at: string;
  }[];
}

/** A ticket the parent's autopilot card names; it links to the ticket. */
export interface AutopilotTicketRef {
  id: string;
  external_id: string;
  title: string;
}

/** The autopilot of a plan rooted at a milestone or parent ticket. */
export interface SubtreeAutopilot {
  root_id: string;
  autopilot: AutopilotView;
  /** Work items under the parent the autopilot plans over, and how many are open. */
  total_items: number;
  open_items: number;
  next_up: AutopilotTicketRef[];
  waiting_on_person: AutopilotTicketRef[];
  blocked: AutopilotTicketRef[];
  /** The parent or an ancestor running its own workflow; the autopilot waits for it. */
  running_above: AutopilotTicketRef | null;
  /** Initiatives and parents above whose autopilot is on and also starts work here. */
  also_driven_by: AutopilotTicketRef[];
}

export interface WorkspacePace {
  workspace_slug: string;
  per_day: number | null;
  completed: number;
  basis: ForecastBasis;
}

export interface ScheduleTargetInput {
  ticket_id: string;
  /** Omitted leaves the date alone; null clears it. */
  target_date?: string | null;
  plan_order?: number | null;
}

export interface ScheduleProposal {
  id: string;
  source: "draft" | "chat";
  mode: ScheduleMode | null;
  rationale: string;
  items: ScheduleTargetInput[];
  created_at: string;
}

export interface LedgerItem {
  id: string;
  external_id: string;
  title: string;
}

/**
 * Whether the initiative is finished on main, apart from what ticket states say
 * (`services/initiative_done_ledger.py`). Each work item is in exactly one bucket.
 */
export interface DoneLedger {
  on_base: LedgerItem[];
  /** Landed on its tree's branch; the tree is not on main yet. */
  landed_not_on_base: LedgerItem[];
  /** Done with no landing recorded: a question to check, not a verdict. */
  done_not_landed: LedgerItem[];
  dropped: LedgerItem[];
  open_by_status: Partial<Record<NodeStatus, LedgerItem[]>>;
  total: number;
  open_count: number;
  finished: boolean;
}

/**
 * One friction loop under an initiative: a thing that keeps forcing a person to
 * step in, however many runs filed it (`services/friction`). Identity is the
 * loop, not the ticket and not the run, so `evidence_count` is how often it has
 * been filed — scoped to the tickets in this initiative's own plan graph.
 */
export interface FrictionLoopRow {
  loop_key: string;
  loop: string;
  /** The role a person was forced into (`FrictionRole`). */
  role: string;
  /** The cheapest exit in the ladder that could still close this loop. */
  cheapest_exit: string;
  /** The rest of the ladder behind it, cheapest first; shown muted. */
  later_exits: string[];
  evidence_count: number;
  last_seen_at: string;
}

/** The loops one workspace owns the fix for. A workspace owning none has no group. */
export interface FrictionGroup {
  workspace_slug: string;
  loop_count: number;
  loops: FrictionLoopRow[];
}

/** A record that named neither an outside judge nor an improvement metric, or only one. */
export interface FrictionIncompleteRow {
  loop: string;
  /** Which of `outside_judge` / `improvement_metric` the record did not name. */
  missing: string[];
  ticket_external_id: string;
}

/**
 * Which loops under this initiative keep forcing a person to step in, how often,
 * and which workspace owns the fix — the one sentence the Friction tab answers.
 *
 * Rides `InitiativePlanView` the way `done_ledger` and `drive` do, so the plan
 * read already on screen is the only read this panel needs. Individual evidence
 * records are NOT here: the plan is polled every 30 seconds and the largest
 * initiative's subtree already holds 14,511 artifacts, so they are fetched per
 * loop on expand (`frictionEvidence`).
 */
export interface FrictionRollUp {
  /** By loop count descending, then slug ascending. */
  groups: FrictionGroup[];
  incomplete: FrictionIncompleteRow[];
  /** The loop rows the panel renders, incomplete records excluded. */
  total_loops: number;
}

/** One filing of a loop: the run and ticket it was filed on, and what was manual. */
export interface FrictionEvidenceRecord {
  ticket_id: string;
  ticket_external_id: string;
  ticket_title: string;
  run_id: string;
  what_was_manual: string;
  should_the_system_have_handled_it: boolean;
  /** A later filing whose role, exit or owner workspace differed from the loop's. */
  disagreement: string;
  created_at: string;
}

export interface FrictionEvidenceList {
  loop_key: string;
  loop: string;
  evidence: FrictionEvidenceRecord[];
}

/**
 * One wrong result under an initiative: a correctness defect in work the
 * pipeline already COMPLETED (`services/wrong_result`). The twin of a friction
 * record and never the same row — friction counts effort, this counts outcome,
 * and the whole ticket exists because the first could not see the second.
 *
 * `criterion` is `""` when NO criterion covered the defect. That blank is the
 * point, not missing data: it is the case the instrument was written for, and
 * the panel renders it as "No criterion covered it" rather than as an empty cell.
 */
export interface WrongResultRow {
  /** The defect's identity: the normalized statement, scoped to its ticket. */
  result_key: string;
  ticket_id: string;
  ticket_external_id: string;
  what_was_wrong: string;
  /** The ticket's own criterion text, or `""` when none covered the defect. */
  criterion: string;
  /** `run:<run_code>` | `operator` | `control_plane` — `settled_by`'s spelling. */
  completed_by: string;
  /** How the defect was actually found (`DiscoveredBy`). */
  discovered_by: string;
  how_discovered: string;
  /** Carried as its own answer, never encoded in `discovered_by`. */
  could_a_check_have_caught_it: boolean;
  first_seen_at: string;
}

/** The wrong results one workspace owns the fix for. */
export interface WrongResultGroup {
  workspace_slug: string;
  result_count: number;
  results: WrongResultRow[];
}

/** One window's counts. Both windows carry all four, and no zero is suppressed. */
export interface OutcomeWindowCounts {
  /** The EFFORT count, which AC6 forbids reporting on its own. */
  friction_records: number;
  wrong_results: number;
  uncovered_by_any_criterion: number;
  /** Tickets in the plan graph that entered `wont_do` or `parked` in the window. */
  abandoned: number;
}

/**
 * What this initiative completed that turned out to be wrong, and whether its
 * falling friction count is progress or abandonment — the one sentence the
 * Outcome tab answers.
 *
 * Rides `InitiativePlan` the way `friction` and `done_ledger` do, so the plan
 * read already on screen is the only read the panel needs. `reading` is the
 * SERVER's word and the client derives none of its own: a second derivation is
 * a second answer to one number, and the two disagree the day the rule changes.
 */
export interface OutcomeRollUp {
  /** By result count descending, then slug ascending. */
  groups: WrongResultGroup[];
  total_results: number;
  uncovered_by_any_criterion: number;
  /** 21, the same window the plan page already prints for pace. */
  window_days: number;
  current: OutcomeWindowCounts;
  previous: OutcomeWindowCounts;
  /** `progress` | `may_be_measuring_abandonment` | `not_enough_data`. No default. */
  reading: string;
}

export interface InitiativePlan {
  id: string;
  external_id: string;
  title: string;
  description: string;
  state: TicketState;
  mode: ScheduleMode;
  notes: string;
  target_date: string | null;
  forecast_date: string | null;
  planned_date: string | null;
  drift_days: number | null;
  status: ScheduleStatus;
  /** Open milestones with no forecast; when > 0 `forecast_date` is null. */
  unforecast_milestones: number;
  milestones: MilestoneSchedule[];
  paces: WorkspacePace[];
  window_days: number;
  pending_proposal: ScheduleProposal | null;
  nodes: PlanNode[];
  /** Ticket ids on the critical path, first to last. */
  critical_path: string[];
  /** Ticket ids caught in a dependency cycle. */
  cyclic: string[];
  lanes: string[];
  autopilot: AutopilotView;
  done_ledger: DoneLedger;
  /** Whether the triage thread wakes itself on a stall, and how its last wake went. */
  drive: DriveView;
  /** Which loops keep forcing a person to step in, and who owns the fix. */
  friction: FrictionRollUp;
  /** What this initiative completed that turned out to be wrong, and how to read
   * its falling friction count. Always present, the empty state included. */
  outcome: OutcomeRollUp;
  generated_at: string;
}

export interface PlannerMessage extends ChatMessageView {
  status: "pending" | "complete" | "failed";
  turn_mode: "chat" | "draft";
}

export interface PlannerSnapshot {
  initiative_id: string;
  messages: PlannerMessage[];
  /** The running turn's assistant row; null when idle. */
  active_turn_id: string | null;
  /** The provider/model the next turn runs on. */
  runtime: WorkspaceRuntimeSettings;
  /** The workspace the next turn runs in; null while none is checked out. */
  workspace_slug: string | null;
}

/** Initiatives span workspaces, so they are read here rather than through the
 * workspace-scoped ticket list. Writes reuse the ticket endpoints. */
export const initiativeApi = {
  initiatives: () => request<InitiativeView[]>("/api/initiatives"),
  initiative: (id: string) => request<InitiativeView>(`/api/initiatives/${id}`),
  /** Tickets of any type but initiative, in any workspace, the initiative does not cover yet. */
  initiativeMemberCandidates: (id: string, search: string) =>
    request<InitiativeMilestone[]>(
      `/api/initiatives/${id}/member-candidates?search=${encodeURIComponent(search)}`,
    ),
  /** Track a ticket and its subtree without re-parenting it. */
  addInitiativeMember: (id: string, ticketId: string) =>
    request<InitiativeView>(`/api/initiatives/${id}/members`, {
      method: "POST",
      body: JSON.stringify({ ticket_id: ticketId }),
    }),
  removeInitiativeMember: (id: string, ticketId: string) =>
    request<void>(`/api/initiatives/${id}/members/${ticketId}`, { method: "DELETE" }),
  attachableMilestones: () =>
    request<InitiativeMilestone[]>("/api/initiatives/attachable-milestones"),
  createInitiative: (body: { title: string; description?: string; priority?: number }) =>
    request<TicketDetail>("/api/tickets", {
      method: "POST",
      body: JSON.stringify({ ...body, work_item_type: "initiative" }),
    }),
  /** Instant keyword themes plus a paced sprint, from work no initiative owns. */
  initiativeSuggestions: (sprintDays: number) =>
    request<InitiativeSuggestionSet>(`/api/initiatives/suggestions?sprint_days=${sprintDays}`),
  /** One agent turn over the same candidates; holds the request until it answers. */
  agentInitiativeSuggestions: (sprintDays: number, signal?: AbortSignal) =>
    request<InitiativeSuggestionSet>("/api/initiatives/suggestions/agent", {
      method: "POST",
      body: JSON.stringify({ sprint_days: sprintDays }),
      signal,
    }),
  /** Create every kept suggestion; the server checks the whole batch before writing. */
  applyInitiativeSuggestions: (initiatives: InitiativeDraft[]) =>
    request<{ created: CreatedInitiative[] }>("/api/initiatives/suggestions/apply", {
      method: "POST",
      body: JSON.stringify({ initiatives }),
    }),
  /** Open features and bugs that could join a sprint-style initiative; never integration reviews. */
  initiativeAddableWork: (id: string, search: string) =>
    request<SuggestedItem[]>(`/api/initiatives/${id}/addable-work?search=${encodeURIComponent(search)}`),
  initiativePlan: (id: string) => request<InitiativePlan>(`/api/initiatives/${id}/plan`),
  /**
   * One friction loop's evidence records, scoped exactly as its `evidence_count`
   * on the plan payload is — so `evidence.length` equals that count. A loop with
   * no evidence under this initiative is a 404, not an empty list.
   */
  frictionEvidence: (id: string, loopKey: string) =>
    request<FrictionEvidenceList>(
      `/api/initiatives/${id}/friction/loops/${encodeURIComponent(loopKey)}/evidence`,
    ),
  updateInitiativePlan: (
    id: string,
    body: { mode?: ScheduleMode; notes?: string; targets?: ScheduleTargetInput[] },
  ) =>
    request<InitiativePlan>(`/api/initiatives/${id}/plan`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  resolveScheduleProposal: (id: string, proposalId: string, action: "accept" | "discard") =>
    request<InitiativePlan>(`/api/initiatives/${id}/plan/proposals/${proposalId}/${action}`, {
      method: "POST",
    }),
  setAutopilot: (id: string, body: AutopilotChange) =>
    request<InitiativePlan>(`/api/initiatives/${id}/autopilot`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /** Drive: the initiative's triage thread wakes itself when the initiative stalls. */
  setDrive: (id: string, enabled: boolean) =>
    request<InitiativePlan>(`/api/initiatives/${id}/drive`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  /** The autopilot of a milestone or parent ticket (an initiative's is on its plan). */
  ticketAutopilot: (id: string) => request<SubtreeAutopilot>(`/api/tickets/${id}/autopilot`),
  setTicketAutopilot: (id: string, body: AutopilotChange) =>
    request<SubtreeAutopilot>(`/api/tickets/${id}/autopilot`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /** Queue named tickets if the plan says they are ready; returns id -> outcome. */
  startInitiativeWork: (id: string, ticketIds: string[]) =>
    request<Record<string, StartWorkOutcome>>(`/api/initiatives/${id}/work`, {
      method: "POST",
      body: JSON.stringify({ ticket_ids: ticketIds }),
    }),
  markNeedsPerson: (id: string, ticketIds: string[], needsPerson: boolean) =>
    request<InitiativePlan>(`/api/initiatives/${id}/needs-person`, {
      method: "POST",
      body: JSON.stringify({ ticket_ids: ticketIds, needs_person: needsPerson }),
    }),
  plannerChat: (id: string) => request<PlannerSnapshot>(`/api/initiatives/${id}/planner`),
  sendPlannerMessage: (id: string, content: string, mode: "chat" | "draft" = "chat") =>
    request<PlannerSnapshot>(`/api/initiatives/${id}/planner/messages`, {
      method: "POST",
      body: JSON.stringify({ content, mode }),
    }),
  stopPlannerTurn: (id: string) =>
    request<PlannerSnapshot>(`/api/initiatives/${id}/planner/stop`, { method: "POST" }),
  setPlannerRuntime: (id: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`/api/initiatives/${id}/planner/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /** `initiativeId` null detaches the milestone, leaving it a workspace root. */
  setMilestoneInitiative: (milestoneId: string, initiativeId: string | null) =>
    request<TicketDetail>(`/api/tickets/${milestoneId}`, {
      method: "PATCH",
      body: JSON.stringify({ parent_ticket_id: initiativeId ?? "" }),
    }),
};
