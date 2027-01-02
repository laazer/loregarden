import type { RepositoryState } from "./workspaceRepositoryTypes";
import type { TicketDependencyRef } from "./ticketEdgeTypes";
import type { LogLine } from "./runLogTypes";
import type { AgentRetry, BlockedOn, BlockKind, WaitingOnRef } from "./waitingTypes";

export type { TicketDependencyRef };
export type { AgentRetry, BlockedOn, BlockKind, WaitingOnRef };

// Shared API type definitions for the Loregarden client.
// Split out of client.ts so the module boundary separates data shapes from calls.

export type TicketState =
  | "backlog"
  | "in_progress"
  | "blocked"
  /** Waiting on a person, and deliberately not holding its parent up. */
  | "parked"
  | "done"
  | "wont_do";
/**
 * What is executing on a ticket, which `state` does not say: most of the
 * in-progress pile is idle between stages. Derived server-side from the run
 * tables — see services/tickets/ticket_activity.py.
 */
export type TicketActivity = "running" | "awaiting" | "queued" | "idle";
export type StageStatus = "pending" | "running" | "blocked" | "awaiting" | "done" | "wont_do";
export type WorkItemType = "initiative" | "milestone" | "feature" | "capability" | "task" | "bug";

/**
 * Why a leaf piece will not be dispatched, and the one action that clears it.
 *
 * Runnable is derived, never stored: a leaf (no owned children) runs when it is
 * not conceptual and has success criteria. A piece that fails either test gets
 * a named start hold instead of silently never being picked. A hold is a
 * refusal plus a history record — it is never a block, a `BlockKind` or a
 * `WaitingOnRef` — so no surface renders it in the tone of a failure.
 *
 * Null for a runnable piece, and for every non-leaf: an assembly's own hold is
 * `subtree_start_hold`, which is a different fact with a different owner.
 */
export type StartHoldCode = "conceptual" | "no_criteria";
/** The single control offered: resolve_conceptual wins when both codes hold. */
export type StartHoldClearAction = "resolve_conceptual" | "add_criteria";

export interface StartHold {
  /** Ordered `conceptual` then `no_criteria`; never empty on a real hold. */
  codes: StartHoldCode[];
  /** One short sentence per held code. */
  reasons: Partial<Record<StartHoldCode, string>>;
  clear_action: StartHoldClearAction;
}

/**
 * What a piece points at to show its approach was tried or built, not only
 * reasoned — required before its conceptual flag can be cleared. Discriminated,
 * because the server refuses any other shape; empty means unset.
 */
export type ValidationReference =
  | { kind: "ticket"; ticket_id: string }
  | { kind: "artifact"; artifact_id: string };

export interface TicketSummary {
  id: string;
  external_id: string;
  /** The id this ticket read as before the id restructure; "" for newer tickets.
   *  Optional like the other server-defaulted fields here, so a fixture does not
   *  have to name it to build a ticket. */
  legacy_external_id?: string;
  title: string;
  state: TicketState;
  priority: number;
  workspace_slug: string;
  workflow_stage_key: string;
  workflow_stage_status: StageStatus;
  workflow_stage_name: string;
  run_code: string;
  work_item_type: WorkItemType;
  parent_ticket_id: string | null;
  milestone: string;
  branch: string;
  /** Free-form labels. Empty when the ticket is untagged. */
  tags?: string[];
  child_count: number;
  /** The agent this ticket's current stage would dispatch, derived server-side.
   *  Not the `next_agent` pin: that is empty for most of a ticket's life, so
   *  reading it as a standing fact showed a stale agent or none at all. */
  current_stage_agent?: string;
  activity?: TicketActivity;
  stages?: WorkflowStageView[];
  /** Who can unblock it, when blocked (749). Null while nothing is blocked. */
  block_kind?: BlockKind | null;
  /** What it waits for, derived server-side; null when it is not stuck. */
  blocked_on?: BlockedOn | null;
  /** Who starts the re-run, when `blocked_on` is "agent"; null otherwise. */
  agent_retry?: AgentRetry | null;
  /** The tickets it waits for: blocked descendants, or unmet prerequisites. */
  waiting_on?: WaitingOnRef[];
  /** The bottom of each unmet-prerequisite chain under it: what has to move
   *  first. Equal to the direct prerequisites when no chain is deeper than one. */
  root_blockers?: WaitingOnRef[];
  /** Why this leaf will not be dispatched; null when it is runnable or is not a leaf. */
  start_hold?: StartHold | null;
}

/** Board-wide counts: tickets per state, and how many are actually moving. */
export interface TicketStatusSummary {
  backlog: number;
  in_progress: number;
  blocked: number;
  /** Owed by a person; the rest of the subtree carries on without it. */
  parked?: number;
  done: number;
  wont_do: number;
  running: number;
  awaiting: number;
  queued: number;
  /** In progress with nothing running, queued, or awaiting an answer. */
  idle: number;
}

export interface CalendarEventView {
  id: string;
  title: string;
  starts_at: string;
  ends_at: string | null;
  kind: "cron" | "scheduled" | "one_time" | "plan" | "run" | "wake";
  ticket_id: string | null;
  description: string | null;
}

/** The orchestrator split a ticket into parts: at which stage, when, and the limits it was over. */
export interface TicketSplit {
  stage_key: string;
  split_at: string;
  over_limits: string[];
}

export interface TicketTreeNode {
  id: string;
  external_id: string;
  title: string;
  state: TicketState;
  priority: number;
  work_item_type: WorkItemType;
  workspace_slug?: string;
  workflow_stage_name: string;
  workflow_stage_status: StageStatus;
  child_count: number;
  /** The orchestrator split it into parts; its children are those parts. */
  was_split?: boolean;
  /** What it waits for, derived server-side; absent or null when it is not stuck. */
  blocked_on?: BlockedOn | null;
  /** Who starts the re-run, when `blocked_on` is "agent"; null otherwise. */
  agent_retry?: AgentRetry | null;
  /** Its unfinished prerequisites — the waits the tree cannot draw. */
  waiting_on?: WaitingOnRef[];
  children: TicketTreeNode[];
  /** A leaf copy under an initiative that tracks this ticket as a member; the real row sits under its parent. */
  member_link?: boolean;
  /** The member's real parent (empty when it has none). */
  home_parent_external_id?: string;
}

export interface WorkflowStageView {
  key: string;
  name: string;
  status: StageStatus;
  order?: number;
  agent_id: string;
  skill_name: string;
  optional: boolean;
  note: string;
  stage_type: string;
  agents: { agent_id: string; skill_name: string }[];
  model?: string;
}

export interface WorkflowTransition {
  from: string;
  to: string;
  when?: string;
  agent_id?: string;
}


/** A coding harness outside loregarden that an operator can hand a ticket to. */
export type ExternalHarness = "claude_code" | "codex" | "cursor" | "other";

export interface ExternalHarnessPrompt {
  harness: ExternalHarness;
  ticket_id: string;
  external_id: string;
  workspace_slug: string;
  prompt: string;
}


export interface TicketDetail extends TicketSummary {
  /**
   * Present only on responses that start work. The slot pool is shared with the
   * queue board, so a start can come back queued rather than started — the
   * ticket looks identical either way, which is why the server says so here.
   */
  admission?: {
    admitted: boolean;
    slot_number: number | null;
    position: number | null;
    message: string;
  } | null;
  description: string;
  acceptance_criteria: string[];
  /** Each criterion's stable id, in the same order; sent back with an edit. */
  acceptance_criterion_ids?: string[];
  /** The subset of `acceptance_criteria` an operator has checked off. */
  checked_acceptance_criteria: string[];
  /** What the spec ruled out of scope, each entry with its reason. */
  out_of_scope?: string[];
  /**
   * Work-model fields (design 2.1); the server has sent these since the
   * work-model migration — see services/piece_model.py.
   *
   * `is_conceptual` plus an empty `acceptance_criteria` are what `start_hold`
   * is derived from, and the estimate bounds are the range a baseline must sit
   * inside. They are optional here because a fixture need not name them.
   */
  is_conceptual?: boolean;
  estimate_low_cycles?: number | null;
  estimate_high_cycles?: number | null;
  /** Snapshotted when the conceptual flag was cleared; actual cycles are compared against it. */
  baseline_estimate_cycles?: number | null;
  /** What showed the approach was tried or built; null while unset. */
  validation_reference?: ValidationReference | null;
  /** Tickets this one waits for (its prerequisites). */
  dependencies?: TicketDependencyRef[];
  /** Tickets waiting on this one. */
  dependents?: TicketDependencyRef[];
  /** Tickets linked for context only — symmetric, and never an ordering constraint. */
  related?: TicketDependencyRef[];
  revision: number;
  last_updated_by: string;
  current_stage_agent: string;
  next_status: string;
  blocking_issues: string;
  /** The block in full; `blocking_issues` may be only a pointer to it. */
  block_message?: string;
  state_locked: boolean;
  workflow_template_slug: string;
  workflow_template_name: string;
  workflow_transitions?: WorkflowTransition[];
  /** This ticket's own override; "" means inherit. */
  compatibility_posture?: string;
  /** What applies after inheritance, and where it came from. */
  resolved_compatibility_posture?: string;
  compatibility_posture_source?: string;
  /** Set when the orchestrator split this ticket into parts. */
  split?: TicketSplit | null;
  /** The live orchestration: a run is going even while no agent is (landing, say). */
  active_orchestration?: OrchestrationRunView | null;
  /** Its tree's integration branch, which carries its work to the base in one PR; "" when it lands on the base itself. */
  ships_with?: string;
  /** Whether its landed work is on the base yet; `done` alone does not say. */
  delivery?: Delivery;
  stages: WorkflowStageView[];
  artifacts: {
    diff?: DiffArtifact | null;
    logs?: LogLine[];
    live?: string | null;
    tests?: TestArtifact | null;
    context?: ContextSection[];
    error?: RunErrorArtifact | null;
    /**
     * Stages the control plane re-dispatched by itself after a run died of
     * infrastructure. Present so a stage that silently ran twice cannot: the
     * ticket is deliberately NOT blocked while these accumulate, so no other
     * field on this payload says the work was attempted more than once.
     */
    transient_retries?: TransientRetryNotice[];
    pr?: {
      url: string;
      number: string;
      title: string;
      branch: string;
      body: string;
    } | null;
  };
  orchestration_runtime?: WorkspaceRuntimeSettings;
}

export interface TransientRetryNotice {
  stage_key: string;
  /** Operator-facing sentence, written by the backend with the cause in it. */
  message: string;
  /** Why it was retryable, e.g. "infrastructure". */
  reason: string;
  /** ISO timestamp, "" when the row carried none. */
  at: string;
}

export interface RunErrorArtifact {
  message: string;
  run_code: string;
  agent_id: string;
  stage_key: string;
  command: string;
}

export interface DiffLine {
  type: string;
  ln: string;
  text: string;
}

export interface DiffFileEntry {
  path: string;
  add: number;
  del: number;
}

export interface DiffFileSection {
  path: string;
  add: number;
  del: number;
  lines: DiffLine[];
  truncated?: boolean;
}

export interface DiffArtifact {
  file: string;
  add: string;
  del: string;
  files: string;
  range?: string;
  file_entries?: DiffFileEntry[];
  sections?: DiffFileSection[];
  /** @deprecated legacy flat diff — use sections */
  lines?: DiffLine[];
}

export type { LogLine, RunLog, RunMessage, RunMessagesPayload } from "./runLogTypes";

/**
 * A question asked while a run was working — an aside.
 *
 * Answered by a read-only observer reading the run's log, not by the run
 * itself; `observed_*` describes what the question was about, never what
 * produced the answer.
 */
export interface BtwExchange {
  id: string;
  ticket_id: string;
  question: string;
  answer: string;
  status: "pending" | "answered" | "failed";
  error: string;
  escalated: boolean;
  /** Why the aside cannot be put to the running agent, or "" when it can. */
  escalation_refusal: string;
  observed_run_id: string | null;
  observed_agent_id: string | null;
  observed_stage_key: string | null;
  observed_run_active: boolean;
  created_at: string;
  answered_at: string | null;
}

/** One agent run inside a ledger visit. */
export interface LedgerAttempt {
  run_id: string;
  run_code: string;
  agent_id: string;
  skill_name: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  duration_seconds: number | null;
  /** The end of a failed run's stderr, where its error is; "" for any other run. */
  error_tail: string;
  /** A run moved onto a fallback provider: the one it moved off, the one it ran
   *  on, and why (a `ProviderUnavailableCause`). All "" on a run that did not switch. */
  switched_from?: string;
  ran_on?: string;
  switch_cause?: string;
}

/** One contiguous stretch of work on a stage. */
export interface LedgerVisit {
  stage_key: string;
  /** Above 1 means the pipeline came back to this stage. */
  visit_number: number;
  status: string;
  /** Distinct lanes rather than repeated attempts. */
  is_parallel: boolean;
  attempts: LedgerAttempt[];
  /**
   * How long this visit spent queued for machine capacity before it started,
   * or null when it was under the measured 5-second floor — one of 1912's five
   * gate leases was granted in 0.1s, and a row saying "waited 0s" says nothing.
   *
   * Optional as well as nullable so a reader built before the field existed
   * still typechecks; both spellings mean the same thing, which is *absent*.
   * Never read a missing value as zero: that would claim a measurement.
   */
  capacity_wait_seconds?: number | null;
  /** Whether that wait was a re-acquire after a park a person had to resolve. */
  capacity_wait_after_park?: boolean;
}

/**
 * What a ticket spent waiting for the machine rather than working.
 *
 * Null on the ledger when the capacity ledger is switched off, or when the
 * ticket predates it and has no lease rows at all. Absent is not zero.
 */
export interface CapacityWait {
  total_seconds: number;
  /** Trips to the line, which is at most one per orchestration run. */
  lease_count: number;
  /** Of the total, how much was paid again after a park. */
  reacquired_seconds: number;
}

export interface TicketLedger {
  visits: LedgerVisit[];
  total_runs: number;
  reworked_stages: string[];
  total_seconds: number;
  capacity_wait?: CapacityWait | null;
}

/** One row from the raw ticket artifact feed (Artifacts tab). */
/**
 * Freshness vocabulary for a derived knowledge artifact (lg-code-knowledge-1189).
 *
 * Five members, one closed enum, never a boolean: a boolean has to compute FRESH
 * as "no drifts found", which over an empty anchor list is true — absence of
 * evidence reported as positive evidence. `unanchored` is the day-one state of
 * nearly every document in the corpus, so it is the common case and not an edge.
 */
export type DocumentFreshnessState =
  | "fresh"
  | "drifted"
  | "unanchored"
  | "source_gone"
  | "detector_unavailable";

/** One anchored source file and how it stands against the checkout in front of us. */
export interface DocumentAnchorDrift {
  /** Repository-relative tracked path, as the anchor stored it. */
  path: string;
  drift: "changed" | "missing";
}

/**
 * How a document stands against the sources it derives from, as it rides in on
 * the row that carries the document. Recomputed server-side on every read.
 */
export interface DocumentFreshness {
  state: DocumentFreshnessState;
  /** When the anchor set was last written; null for a document never anchored. */
  anchored_at: string | null;
  anchor_count: number;
  /** What MOVED, and nothing else; how many were read is `anchor_count`. */
  drifts: DocumentAnchorDrift[];
  /** Cited paths that resolve to no tracked file here, awaiting a human attestation. */
  foreign_citations: string[];
  /**
   * How many of this document's OWN citations resolve to a file tracked in the
   * repository — how many anchors a re-anchor would write right now. Distinct
   * from `anchor_count`, which is how many were written at the last anchoring
   * and is 0 for every never-anchored document. This is what tells a document
   * that can be anchored this second apart from one that cites no source at
   * all; both are `unanchored` with a count of 0.
   *
   * Optional, and read STRICTLY against 0 rather than through a `?? 0`: a
   * payload that does not carry it must leave the re-anchor OFFERED. Withholding
   * the only remedy in the product from a document that has one is the defect;
   * offering it to a document that turns out to have nothing to anchor costs a
   * refusal the server states in words.
   */
  anchorable_citation_count?: number;
  /** One sentence naming why the state is what it is; "" when there is nothing to say. */
  reason: string;
}

export interface TicketArtifactItem {
  id: string;
  kind: string;
  title: string;
  run_id: string | null;
  /** From the row's run, else a `stage_key` its content names; null when neither says. */
  stage_key: string | null;
  /** Platform bookkeeping (dispatch markers, run context, run-log pointers), not work output. */
  system: boolean;
  evidence_kind: string;
  commit_sha: string;
  created_at: string | null;
  /** The FULL stored size, even when `content` below is only the head of it. */
  content_bytes: number;
  content: unknown;
  /**
   * Present, and only present, when the feed shortened this row's `content` to
   * stay under its per-row bound. The single-artifact read path
   * (`api.ticketArtifact`) returns the whole of it, unmarked.
   */
  content_truncated?: boolean;
  /** UTF-8 size of the shortened `content`, beside `content_bytes` for the whole. */
  content_shown_bytes?: number;
  /**
   * How this row stands against the sources it derives from. Present only on
   * documents (a run log has no anchor set), and it RIDES IN ON THE ROW: the
   * chip never asks for it, because a per-row query over a 525-row feed is the
   * design failing (the lg-code-knowledge-1149 precedent).
   */
  freshness?: DocumentFreshness;
}

export interface TicketArtifactsFeed {
  items: TicketArtifactItem[];
  total: number;
}

/** Where one item of a handoff checklist stands, as its author reported it. */
export type HandoffItemStatus = "complete" | "incomplete" | "deferred" | "blocked";

/** How much a checklist claim rests on: an artifact, a person, or the agent's word. */
export type HandoffItemCertainty = "verified" | "user_confirmed" | "inferred";

export interface HandoffItem {
  item_key: string;
  item: string;
  required: boolean;
  status: HandoffItemStatus;
  evidence: string;
  certainty: HandoffItemCertainty;
}

/** One handoff between two agents (`services/handoff_feed.py`). */
export interface HandoffEntry {
  id: string;
  ticket_id: string;
  ticket_external_id: string;
  ticket_title: string;
  workspace_slug: string;
  run_id: string | null;
  created_at: string;
  from_agent: string;
  to_agent: string;
  required_items_met: number | null;
  /** Required items whose claim still stands; null on a handoff from before the
   * count had its own field, when `required_items_met` was that count. */
  required_items_proven: number | null;
  total_required_items: number | null;
  checklist: HandoffItem[];
  note: string;
  /** Why the stored document could not be read, or "" when it was. */
  unreadable: string;
}

export interface HandoffFeed {
  items: HandoffEntry[];
  /** Every handoff in scope; `items` is the newest of them. */
  total: number;
}

/** A third-party MCP server the control plane knows about. */
export interface McpServerView {
  id: string;
  name: string;
  description: string;
  transport: string;
  url: string;
  command: string;
  args: string[];
  /** Name of the env var holding the credential — never the credential. */
  auth_env_var: string;
  /** Whether that variable is set where the server runs. */
  auth_present: boolean;
  enabled: boolean;
  /** "prompt" — every call asks; "auto" — the server is trusted to run unattended. */
  tool_policy: string;
  /** Calls per minute the server will accept. 0 means no ceiling. */
  rate_limit_per_min: number;
  /** Empty means never checked — not the same as checked and failing. */
  last_checked_at: string;
  /**
   * Why the last check ended the way it did, as a closed value rather than a
   * sentence: one of `answered`, `http_error`, `not_json_rpc`,
   * `refused_initialize`, `timed_out`, `not_configured`,
   * `command_not_found`, `credential_missing`, `transport_error`, or
   * `not_recorded` (nobody recorded one — never a guessed cause).
   *
   * This, and never `last_health_error` prose, is what the health badge reads.
   * Kept a `string` like `transport` and `tool_policy` beside it, so a value
   * this client has not met yet arrives rather than failing to parse.
   */
  last_health_outcome: string;
  /** Derived server-side from the outcome: true only for `answered`. */
  last_health_ok: boolean;
  last_health_latency_ms: number;
  last_health_error: string;
  /** Tools the server reported when it was last checked. */
  tools: string[];
  /** Empty means never listed — not the same as a server that listed nothing. */
  tools_listed_at: string;
  created_at: string;
  updated_at: string;
}

/** One permission decision, as the bridge recorded it. */
export interface McpToolCallView {
  id: string;
  run_id: string;
  ticket_id: string;
  agent_id: string;
  tool_name: string;
  server_name: string;
  decision: string;
  /** How long the decision took; for a prompted call, the operator's wait. */
  decision_ms: number;
  created_at: string;
}

/** One server's traffic, as the permission bridge saw it. */
export interface McpServerActivity {
  calls: number;
  calls_in_window: number;
  /** Decisions per minute over `window_minutes` — not proxied requests. */
  calls_per_min: number;
  window_minutes: number;
  /** Agents that actually called this server, not agents that could. */
  agent_ids: string[];
  /** Empty when this server has never been called. */
  last_call_at: string;
}

export interface McpTelemetry {
  by_server: Record<string, number>;
  by_decision: Record<string, number>;
  per_server: Record<string, McpServerActivity>;
  window_minutes: number;
  calls_per_min: number;
  recent: McpToolCallView[];
}

/** Which of Loregarden's own tools run without stopping for an approval. */
export interface McpPolicy {
  auto_approved: string[];
  /** Denied outright to an orchestrated agent, however it was granted. */
  orchestrated_denied: string[];
}

export interface McpServerInput {
  name: string;
  description?: string;
  transport: string;
  url?: string;
  command?: string;
  args?: string[];
  auth_env_var?: string;
  enabled?: boolean;
  tool_policy?: string;
  rate_limit_per_min?: number;
}

export interface TestArtifact {
  summary: string;
  color?: string;
  cmd: string;
  rows: { name: string; status: string; dur: string; msg?: string }[];
}

export interface ContextSection {
  // Absent on stage reports, which the Context tab renders per-stage instead.
  title?: string;
  rows?: { k: string; v: string }[];
  stage_key?: string;
  status?: string;
  confidence?: number;
  reroute_to_stage?: string | null;
  reroute_to_agent?: string | null;
  reroute_context?: string;
}

export interface WorkspaceSummary {
  id: string;
  slug: string;
  name: string;
  repo_path: string;
  repo_root: string;
  repo_exists: boolean;
  /** What is at `repo_root`; `missing` and `empty` can have a repository created there. */
  repo_state: RepositoryState;
  ticket_count: number;
  blocked_count: number;
  workflow_template_slug: string;
  /** ISO time the operator archived it; null while active. */
  archived_at: string | null;
  cli_adapter: string;
  claude_model: string;
  cursor_model: string;
  codex_model?: string;
  lmstudio_base_url: string;
  lmstudio_model: string;
  opencode_model?: string;
  claude_effort?: string;
  cursor_effort?: string;
  lmstudio_effort?: string;
  opencode_effort?: string;
}

export interface RuntimeOption {
  id: string;
  label: string;
  /** Adapter options only: false when that CLI is not installed on this machine. */
  available?: boolean;
}

/** Which adapter/model/effort a run started right now would actually use, and
 *  the precedence tier that decided each one. The pin selects usually read
 *  "Default", which says nothing about what the CLI will pick. */
export interface RuntimeEffective {
  cli_adapter: string;
  cli_adapter_source: string;
  model: string;
  model_source: string;
  effort: string;
  effort_source: string;
  supports_model: boolean;
  supports_effort: boolean;
}

export interface RuntimeOptions {
  cli_adapters: RuntimeOption[];
  claude_models: RuntimeOption[];
  cursor_models: RuntimeOption[];
  codex_models?: RuntimeOption[];
  /** Models Codex runs but hides from its own picker; offered only when already pinned. */
  codex_unlisted_models?: RuntimeOption[];
  lmstudio_models?: RuntimeOption[];
  opencode_models?: RuntimeOption[];
  claude_efforts?: RuntimeOption[];
  cursor_efforts?: RuntimeOption[];
  lmstudio_efforts?: RuntimeOption[];
  opencode_efforts?: RuntimeOption[];
  /** Cursor model ids that accept an `[effort=...]` bracket override. */
  cursor_effort_models?: string[];
  effective?: RuntimeEffective;
  /** Per-provider discovery state. `claude`/`cursor` are static catalogs and never appear. Optional: a cached 200 from a pre-deploy server has no block, and a missing one reads as `fresh`. `detail` is non-empty only for `unavailable`; `target` is the binary or base URL probed, which the client cannot reconstruct. */
  model_discovery?: Record<"codex" | "lmstudio" | "opencode", { status: DiscoveryStatus; detail: string; target: string }>;
}

export type DiscoveryStatus = "probing" | "fresh" | "stale" | "unavailable";

export interface WorkspaceRuntimeSettings {
  cli_adapter: string;
  claude_model: string;
  cursor_model: string;
  codex_model?: string;
  lmstudio_base_url: string;
  lmstudio_model: string;
  opencode_model?: string;
  claude_effort?: string;
  cursor_effort?: string;
  lmstudio_effort?: string;
  opencode_effort?: string;
}

export interface WorkflowTemplateSummary {
  id: string;
  slug: string;
  name: string;
  description: string;
  stage_count: number;
}

export interface WorkspaceCreateRequest {
  slug: string;
  name: string;
  workflow_template_slug?: string;
  repo_path?: string;
  orchestration_profile_slug?: string;
}

export interface WorkspaceCreateResponse {
  id: string;
  slug: string;
  name: string;
  workflow_template_slug: string;
}

export interface BrowseDirectoryEntry {
  name: string;
  path: string;
  repo_path: string;
}

export interface BrowseImportEntry extends BrowseDirectoryEntry {
  kind: "directory" | "file";
}

export interface BrowseDirectoryResponse {
  current_path: string;
  repo_path: string;
  parent_path: string | null;
  repo_root: string;
  entries: BrowseDirectoryEntry[];
}

export interface BrowseImportDirectoryResponse extends Omit<BrowseDirectoryResponse, "entries"> {
  entries: BrowseImportEntry[];
}

export interface MemoryConfigSettings {
  icloud_root: string;
  obsidian_vault_dir: string;
  obsidian_memory_subdir: string;
  obsidian_learnings_subdir: string;
  obsidian_blogposts_subdir: string;
  obsidian_checkpoints_subdir: string;
  memory_sqlite_url: string;
  database_url: string;
}

export interface MemoryStatus {
  enabled: boolean;
  workspace_slug: string | null;
  obsidian_vault: string | null;
  obsidian_memory_dir: string | null;
  obsidian_learnings_dir: string | null;
  obsidian_blogposts_dir: string | null;
  obsidian_checkpoints_dir: string | null;
  memory_sqlite_path: string | null;
  memory_sqlite_in_icloud: boolean;
  memory_graph_tables: string[];
  memory_graph_node_types: string[];
  memory_graph_excludes: string[];
  database_path: string;
}

export interface MemoryConfigResponse {
  config: MemoryConfigSettings;
  status: MemoryStatus;
  defaults: {
    icloud_root: string | null;
    mobile_documents_dir: string | null;
    obsidian_icloud_dir: string | null;
    obsidian_documents_dir: string | null;
  };
}

/**
 * What a queue is allowed to do with a finished run's work.
 *
 * The four publish steps are a chain, not independent switches: the server
 * stops at the first one that is off, because pushing an uncommitted tree does
 * nothing and a PR needs a pushed branch.
 */
export interface GitAutomationView {
  worktree: boolean;
  commit: boolean;
  push: boolean;
  open_pr: boolean;
  auto_merge: boolean;
  auto_resolve_conflicts: boolean;
  max_conflict_resolve_attempts: number;
  base_branch: string;
}

export interface OrchestrationRunView {
  id: string;
  run_code: string;
  ticket_id: string;
  driver: string;
  profile_slug: string;
  status: string;
  current_stage_key: string;
  error_message: string;
}

export interface WorkspaceWorkflow {
  template_slug: string;
  template_name: string;
  stages: { key: string; name: string; agent_id: string; skill_name: string; optional: boolean; order?: number }[];
  transitions: WorkflowTransition[];
}

// The approval and conversation shapes live in ./chatTypes, re-exported here so
// existing importers keep resolving them from `api/types`.

export type {
  AdapterCapabilities,
  AgentQuestion,
  AgentQuestionOption,
  Approval,
  BaxterChatSessionSummary,
  IgnoreEffect,
  BaxterChatMessagePage,
  BaxterChatSnapshot,
  ChatAdvisoryCause,
  ChatAttachment,
  ChatIntent,
  ChatMode,
  ChatModeName,
  ChatWait,
  TriageMessage,
  TriageRunStatus,
  TriageSendResult,
  TriageSnapshot,
} from "./chatTypes";

export type * from "./studioTypes";

/**
 * One thing the workflow monitor noticed, with the numbers that evidence it.
 *
 * No severity and no suggested action: whether a thrashing stage is a
 * converging rework loop is the rework ledger's call, and it holds the retry
 * cap. The monitor reports the signal and stops.
 */
export interface MonitorFinding {
  condition: string;
  ticket_id: string;
  stage_key: string;
  summary: string;
  evidence: Record<string, string>;
  occurrences: number;
  first_seen: string | null;
  last_seen: string | null;
  /** The ticket the finding is about; blank/null for a workspace-scoped finding. */
  ticket_title: string;
  ticket_external_id: string;
  ticket_state: TicketState | null;
  workspace_slug: string;
}

/**
 * One recorded transition in a ticket's life.
 *
 * The event log is the only place these exist: `tickets.state` holds the current
 * value and a stage's status is overwritten in place, so without these rows
 * there is no record that any transition ever happened.
 */
export interface TicketHistoryEvent {
  id: string;
  type: string;
  ticket_id: string | null;
  workspace_id: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface CreateTicketRequest {
  workspace_slug: string;
  title: string;
  work_item_type: WorkItemType;
  parent_ticket_id?: string | null;
  description?: string;
  acceptance_criteria?: string[];
  priority?: number;
  milestone?: string;
  external_id?: string;
}

export type {
  UsageBreakdownItem,
  UsageMeter,
  UsageMeterStatus,
  UsageProviderSnapshot,
  UsageSnapshot,
} from "./usageTypes";

export interface ImportedTicket {
  external_id: string;
  title: string;
  description?: string;
  work_item_type: WorkItemType;
  acceptance_criteria?: string[];
  priority?: 1 | 2 | 3;
  source_workspace?: string;
}

export interface TicketPlanDraftItem {
  ref: string;
  work_item_type: WorkItemType;
  parent_ref: string | null;
  title: string;
  description: string;
  acceptance_criteria: string[];
  priority: number;
  /** Workflow this item commits onto; "" or absent inherits the workspace default. */
  workflow_template_slug?: string;
  /**
   * Workspace this item commits into; "" means the session's own workspace, and
   * an `initiative` item commits into none. Validated against the session's plan
   * workspaces.
   */
  workspace_slug: string;
  /** Draft refs or existing external ids this item waits on. */
  depends_on: string[];
  /** Draft refs or existing external ids this item relates to. */
  related_to: string[];
  selected: boolean;
}

/** One row of the approved planning-document index; bodies are written after commit. */
export interface TicketPlanDocument {
  ref: string;
  ticket_ref: string;
  kind: string;
  title: string;
  summary: string;
  /** How the document stands against the sources it derives from; absent until the server says. */
  freshness?: DocumentFreshness;
}

/**
 * The commit ledger, readable from the session read WHILE a commit runs, which
 * is where the in-flight and half-commit copy reads its counts from.
 */
export interface TicketPlanCommitLedger {
  /** Draft ref to the external id created for it. */
  items: Record<string, string>;
  /** Edges already written, as opaque keys. */
  edges: string[];
  total_items: number;
  total_edges: number;
}

export interface TicketPlanCommitResult {
  session_id: string;
  created_ticket_ids: string[];
  created_count: number;
  breakdown: Record<string, number>;
  root_ticket_id: string | null;
}

export type CIStatusValue = "pending" | "passing" | "failing" | "partial" | "skipped" | "never_started";
export type AutoFixStatusValue = "pending" | "running" | "succeeded" | "failed" | "refused";

export interface CIRunResult {
  id: string;
  workspace_id: string;
  ticket_id: string;
  status: CIStatusValue;
  provider: string;
  head_sha: string;
  pr_number: number | null;
  external_run_id: string | null;
  logs_url: string | null;
  failure_summary: string | null;
  full_logs: string | null;
  created_at: string;
  updated_at: string;
}

export interface AutoFixAttempt {
  id: string;
  ci_run_result_id: string;
  attempt_number: number;
  run_id: string | null;
  status: AutoFixStatusValue;
  result_summary: string | null;
  created_at: string;
  completed_at: string | null;
}

export interface CIStatusResponse {
  ci_status: CIRunResult | null;
  auto_fix_history: AutoFixAttempt[];
  /** Why the loop is not fixing a failing result (`CIService.withheld`); null when it would or nothing fails. */
  auto_fix_withheld: string | null;
}

/** Where a ticket's landed work stands against the base (`services/base_delivery.py`). */
export type DeliveryState = "not_landed" | "on_base" | "landed_not_on_base";

export interface Delivery {
  state: DeliveryState;
  /** The base it is judged against ("main"). */
  base: string;
  /** Where it landed: the tree's integration branch, or its own. */
  branch: string;
  on_base_sha: string;
  /** The tree root whose publish carries it, while it is not on the base. */
  root_id: string;
  root_ref: string;
  /** The root's pending "Publish failed" card, and what it says, when there is one. */
  publish_card_id: string;
  publish_failure: string;
  /** What loregarden is doing about a failed landing before it asks a person; "" for nothing. */
  landing_repair: string;
}

/** Why a done ticket's ship is not green. `pr_number`/`pr_url` are null iff never_reached_remote. */
export type ShipReason = "failing" | "pending" | "never_reached_remote" | "never_started";

export type PrListingState = "complete" | "incomplete" | "unavailable";

export interface ShipViolation {
  ticket_id: string;
  external_id: string;
  title: string;
  reason: ShipReason;
  pr_number: number | null;
  pr_url: string | null;
  check_names: string[];
  carrying_branch: string;
  ci_run_result: string | null;
}

/** One current probe per workspace; Home and Work items read this and never call gh. */
export interface ShipProbe {
  workspace_id: string;
  workspace_slug: string;
  probed_at: string | null;
  listing_state: PrListingState;
  error: string | null;
  violations: ShipViolation[];
}

export interface DoneTicketShipResponse {
  probes: ShipProbe[];
}

export interface ReloadStatus {
  workspace_slug: string;
  supported: boolean;
  ready: boolean;
  blockers: string[];
  active_agent_runs: { id: string; run_code: string; stage_key: string }[];
  active_orchestrations: { id: string; run_code: string }[];
  running_workflow_tickets: { ticket_id: string; external_id: string }[];
}

/** What changing a ticket's workflow would destroy. See U4e. */
export interface WorkflowReassignmentPreview {
  destructive: boolean;
  current_stage_key: string;
  current_template_slug: string;
  target_template_slug: string;
  target_template_name: string;
  completed_stages: string[];
  resets_to_stage_key: string;
}

export type * from "./gateTypes";
export type * from "./ticketImportTypes";
export type * from "./editorTypes";
export type * from "./studioTypes";

/** Why a provider is refusing work (server `ProviderUnavailableCause`). */
export type ProviderUnavailableCause =
  | "usage_limit"
  | "binary_missing"
  | "auth_failure"
  | "transient_budget_exhausted"
  | "harness_blocked"
  | "provider_error"
  | "model_unavailable";

/** One entry of a workspace's provider fallback order, as saved. */
export interface FallbackChainEntry {
  adapter: string;
  model: string;
  effort: string;
}

/** A saved entry with what this machine can see about it. */
export interface FallbackChainEntryStatus extends FallbackChainEntry {
  installed: boolean;
  /** null: this process has no credential source to read for that provider. */
  sign_in_detected: boolean | null;
}

/** A live mark that a provider is refusing work in the workspace. */
export interface ProviderUnavailabilityView {
  adapter: string;
  cause: ProviderUnavailableCause;
  reset_at: string | null;
  detail: string;
  recorded_at: string;
}

export interface FallbackChainState {
  entries: FallbackChainEntryStatus[];
  unavailable: ProviderUnavailabilityView[];
}
