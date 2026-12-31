/**
 * The Workflow Studio's wire types: agents, their versions, workflow drafts and
 * their stages.
 *
 * Split out of `types.ts` when that file reached its 1200-line cap. One
 * cohesive group — everything under `/api/studio/**` sends or accepts — and
 * `types.ts` re-exports it, so no import anywhere else moves.
 */

import type { WorkflowTransition } from "./types";

export interface StudioGateCheck {
  kind: string;
  title: string;
  impact: string;
}

export interface StudioHandoffCheck {
  kind: string;
  prompt: string;
}

/** A live prompt against its file. Mirrors the server `RoleFileState` enum. */
export type RoleFileState = "matches" | "edited" | "out_of_date" | "no_file" | "unreadable";

/** The live prompt and its file's text, both exactly as stored. */
export interface RoleFileComparison {
  role_file: string;
  state: RoleFileState;
  live_text: string;
  file_text: string;
  /** For a skill: how many of the file's characters a prompt would leave out. */
  file_cut?: number;
}

export interface StudioSkill {
  id: string;
  slug: string;
  name: string;
  description: string;
  body: string;
  /** Empty for a skill with no file. */
  role_file: string;
  role_file_state: RoleFileState | null;
  /** Characters once placeholders are filled in, and how many of them a prompt carries. */
  prompt_length: number;
  prompt_cap: number;
  built_in: boolean;
  version: number;
  created_at: string;
  updated_at: string;
}

/** What `PATCH /api/studio/skills/{slug}` is sent. A name or description left out is reset. */
export interface StudioSkillUpdateBody {
  name: string;
  description: string;
  body: string;
  change_note: string;
}

/** A skill's text as a prompt carries it, split where the cap cuts it. */
export interface SkillPromptText {
  kept: string;
  cut: string;
}

export interface SkillUsage {
  slug: string;
  /** Finished runs. */
  runs: number;
  last_run_at: string | null;
  uses: { workflow: string; stage: string; agent_id: string }[];
}

export interface StudioAgent {
  id: string;
  slug: string;
  name: string;
  description: string;
  role_body: string;
  role_file?: string;
  /** Null on a saved version: only the live prompt has a file to differ from. */
  role_file_state?: RoleFileState | null;
  default_model: string;
  timeout: number;
  default_skill: string;
  mcp_enabled: boolean;
  mcp_tools: string[];
  gate_checks: StudioGateCheck[];
  handoff_checks: StudioHandoffCheck[];
  tool_grants: StudioAgentToolGrants;
  /** Ways the configured grants will not take effect. Empty means checked and clean. */
  tool_grant_warnings: ToolGrantWarning[];
  built_in: boolean;
  read_only?: boolean;
  version?: number;
  created_at: string;
  updated_at: string;
}

/**
 * What `PATCH /api/studio/agents/{slug}` accepts, and nothing else.
 *
 * Mirrors the server's `StudioAgentUpdate`, which sets `extra="forbid"`: any
 * other key is a 422, `slug` included — the slug is fixed after creation, since
 * it is a by-string key with no FK and no single owner, so a rename either
 * rewrites run history or orphans it. The body used to be typed
 * `Partial<StudioAgent>`, the *view* type, which let `tsc` wave through `id`,
 * `version`, `built_in`, `read_only`, `role_file`, `tool_grant_warnings` and
 * both timestamps. Spelling the writable fields out is what makes the next such
 * key a build failure rather than a runtime 422 on the operator's save.
 */
export interface StudioAgentUpdateBody {
  name?: string;
  description?: string;
  role_body?: string;
  default_model?: string;
  timeout?: number;
  default_skill?: string;
  mcp_enabled?: boolean;
  mcp_tools?: string[];
  gate_checks?: StudioGateCheck[];
  handoff_checks?: StudioHandoffCheck[];
  tool_grants?: StudioAgentToolGrants;
  /** Goes on the new version row, not on the agent. */
  change_note?: string;
}

/** How an agent's tool access is decided. Mirrors the server `ToolPosture` enum. */
export type ToolPosture = "inherit" | "allowlist" | "unrestricted";

export interface StudioAgentToolGrants {
  posture: ToolPosture;
  allowed_tools: string[];
  disallowed_tools: string[];
  /** Registered MCP server names; empty grants every enabled server. */
  mcp_servers: string[];
}

export interface ToolGrantWarning {
  code: string;
  message: string;
  tools: string[];
}

/** What a version changed. Mirrors the server `VersionChange` enum. */
export type VersionChange = "first" | "prompt" | "settings" | "tools";

/** One saved version of an agent or a skill. */
export interface PromptVersion {
  version: number;
  created_by: string;
  change_note: string;
  created_at: string;
  /** False when startup or a migration wrote it. */
  by_person: boolean;
  change: VersionChange;
  /** Columns that differ from the version before, the prompt aside. */
  changed_settings: string[];
  /** Agents only. */
  added_tools?: string[];
  /** Read with one version, not with the list. Null there: it was saved without its prompt. */
  prompt?: string | null;
  prompt_before?: string | null;
}

export interface StudioAgentVersion extends PromptVersion {
  added_tools: string[];
  snapshot?: StudioAgent | null;
}

export interface StudioWorkflowVersion {
  version: number;
  created_by: string;
  change_note: string;
  created_at: string;
  snapshot?: StudioWorkflow | null;
}

export interface StudioMcpToolGuide {
  name: string;
  description: string;
  when_to_use: string;
  example: string;
  orchestrator_only: boolean;
  stage_agent: boolean;
}

export interface StudioAgentPreviewProfile {
  description: string;
  model: string;
  default_skill: string;
  timeout: number;
  always_apply: boolean | null;
}

export interface StudioAgentPreview {
  name: string;
  markdown: string;
  sections: string[];
  profile: StudioAgentPreviewProfile;
}

export interface StudioDefaults {
  mcp_tools: string[];
  gate_checks: StudioGateCheck[];
  handoff_checks: StudioHandoffCheck[];
  /** Allowed `skip_when` values, served so the client never mirrors the vocabulary. */
  skip_conditions?: string[];
}

/** How many tickets run on one template, from `GET /api/studio/workflow-usage`. */
export interface WorkflowUsageStats {
  template_slug: string;
  tickets: number;
  /** Of those, not yet done or won't do. */
  open: number;
  /** When a ticket last started on it; naive UTC. */
  last_used_at: string | null;
}

/**
 * The four rungs of an observed run outcome, worst last. The strings are the
 * server's `OutcomeRung` values, which are what sits in the database.
 */
export type ObservedOutcomeRung = "clean_pass" | "passed_after_autofix" | "rerouted" | "blocked";

/**
 * One agent's run record, from `GET /api/studio/agent-run-stats`.
 *
 * The outcome figures are a Beta(not_clean + 0.5, clean_pass + 0.5) posterior
 * over the agent's graded runs, with the interval as exact 2.5th and 97.5th
 * quantiles. The client renders these and rounds for display; it does no
 * posterior arithmetic of its own, and it does no damping of its own either —
 * the interval's width is what says how much evidence a rate rests on.
 */
export interface AgentRunStats {
  agent_id: string;
  /** Finished runs: succeeded, failed or cancelled. */
  runs: number;
  /** Of those, the ones carrying an observed rung. `graded + ungraded == runs`. */
  graded: number;
  /** Of those, the ones with no observed rung: Pending or Undetermined. */
  ungraded: number;
  /** Graded runs whose rung is one of the three other than `clean_pass`. */
  not_clean: number;
  /** `not_clean / graded`; null when nothing is graded. */
  observed_rate: number | null;
  /** The posterior's 2.5th percentile; null when nothing is graded. */
  lower_bound: number | null;
  /** The posterior's 97.5th percentile; null when nothing is graded. */
  upper_bound: number | null;
  /** The most frequent non-clean rung; null when every graded run was clean. */
  dominant_rung: ObservedOutcomeRung | null;
  dominant_rung_count: number;
  /** When its latest run of any status was created; naive UTC. */
  last_run_at: string | null;
  /** The stage it failed at most; null with no failure. */
  worst_stage: string | null;
  worst_stage_failed: number;
}

/** Who could have unblocked a failed run; null when it was never classified. */
export type RunFailureKind =
  | "harness"
  | "work"
  | "decision"
  | "human_action"
  | "tickets"
  | "conflict"
  | "answers";

/** One stage of an agent's record, from `GET /api/studio/agent-runs/{agentId}`. */
export interface AgentStageRecord {
  stage_key: string;
  /** Finished runs: succeeded, failed or cancelled. */
  runs: number;
  failed: number;
  /** `failed` by kind, largest first; sums to `failed`. */
  failed_by_kind: { kind: RunFailureKind | null; count: number }[];
}

export interface AgentRecentRun {
  id: string;
  run_code: string;
  status: "queued" | "running" | "awaiting_permission" | "succeeded" | "failed" | "cancelled";
  stage_key: string;
  failure_kind: RunFailureKind | null;
  /** Naive UTC. */
  created_at: string;
  finished_at: string | null;
  ticket_external_id: string | null;
  ticket_title: string | null;
}

/** Where and why one agent fails: its stages, most failures first, and its latest runs. */
export interface AgentRunRecord {
  agent_id: string;
  stages: AgentStageRecord[];
  recent: AgentRecentRun[];
}

export interface StudioGeneratedAgent {
  name: string;
  slug: string;
  description: string;
  role_body: string;
  default_skill: string;
  mcp_tools: string[];
}

export interface StudioGeneratedWorkflow {
  name: string;
  slug: string;
  description: string;
  stages: StudioWorkflowStage[];
}

export interface ClassifyRoute {
  languages: string[];
  specialties: string[];
  agent_id: string;
  skill_name: string;
  default: boolean;
  /** Stage this route branches to. Empty means continue to the next stage in order. */
  to_stage?: string;
}

export interface ParallelAgentSpec {
  agent_id: string;
  skill_name: string;
  /** Repo-relative prefixes; when set, the lane runs only if the ticket's diff touches one. */
  dispatch_when_paths?: string[];
}

export type StudioExitActionRequirement =
  | { kind: "runtime_capability"; capability_id: string }
  | { kind: "credential"; credential_key: string }
  | { kind: "authority"; authority_scope: string }
  | { kind: "operator_judgment"; decision_prompt: string };

export interface StudioExitActionRequirementCatalog {
  requirement_kinds: StudioExitActionRequirement["kind"][];
  capability_ids: string[];
  credential_keys: string[];
  authority_scopes: string[];
}

export interface StudioExitAction {
  key: string;
  label: string;
  description?: string;
  requirement: StudioExitActionRequirement;
}

export interface StudioWorkflowStage {
  key: string;
  name: string;
  stage_type: "agent" | "classify" | "gate" | "parallel";
  agent_id: string;
  skill_name: string;
  optional: boolean;
  order: number;
  /** When true, authored exit_actions are evaluated before leaving the stage. */
  exit_actions_enabled: boolean;
  /** Typed requirements; empty when exit_actions_enabled is false. */
  exit_actions: StudioExitAction[];
  /** Reaching this stage ends the workflow. */
  terminal?: boolean;
  /** Condition under which this stage is passed over; values from StudioDefaults.skip_conditions. */
  skip_when?: string;
  classify_routes: ClassifyRoute[];
  parallel_agents: ParallelAgentSpec[];
  model: string;
  /**
   * Commands run when a ticket leaves this stage, after the workspace's own
   * transition commands and only while that workspace has gates switched on
   * (`gate_runner.collect_gate_commands`). Assigned in Gate Studio.
   */
  gate_commands: string[];
}

export interface StudioWorkflow {
  id: string;
  slug: string;
  name: string;
  description: string;
  stages: StudioWorkflowStage[];
  transitions: WorkflowTransition[];
  /**
   * Commands run on every handoff of this workflow, whatever the stage: after
   * the workspace's own transition commands, before the stage's, and only while
   * that workspace has gates switched on (`gate_runner.collect_gate_commands`).
   * A command listed at two levels runs once. Assigned in Gate Studio.
   */
  gate_commands: string[];
  stripped_skills?: string[];
  published_template_id: string | null;
  published_template_slug: string;
  built_in?: boolean;
  source_path?: string;
  read_only?: boolean;
  version?: number;
  created_at: string;
  updated_at: string;
}

/** One stage field that differs between a Studio draft and its published template. */
export interface StageFieldDrift {
  field: string;
  draft: string;
  template: string;
}

/**
 * What publishing a Studio draft would change about the workflow that runs.
 *
 * `published: false` means the draft has never been published — not drift.
 * `stranded` counts live tickets currently sitting on a stage the publish would
 * remove; those instances read the live template, so their cursor would point at
 * a stage that no longer exists.
 */
export interface StudioWorkflowDrift {
  slug: string;
  published_template_slug: string;
  published: boolean;
  drifted: boolean;
  stages_added: string[];
  stages_removed: string[];
  stages_changed: Record<string, StageFieldDrift[]>;
  draft_transition_count: number;
  template_transition_count: number;
  /** The workflow-level gate commands each side runs on every handoff. */
  draft_gate_commands: string[];
  template_gate_commands: string[];
  template_version: number;
  stranded: { count: number; stage_keys: string[]; ticket_ids: string[] };
  /** Draft edges a workspace's transition script may not gate. */
  ungated_edges: StudioUngatedEdge[];
  /** Workspaces on this template whose orchestration profile could not be read. */
  unreadable_profiles: string[];
}

/**
 * One draft edge whose workspace transition-script gates may not run: the
 * script passes an edge it does not recognise by name with none of its gates
 * run, and a stage renamed or added here is how an edge gets such a name.
 */
export interface StudioUngatedEdge {
  workspace_slug: string;
  from_stage: string;
  to_stage: string;
  /** `new_edge`: never asked about; `last_unmodeled`: rejected last time it ran. */
  reason: "new_edge" | "last_unmodeled";
}

/** One stored rule as the Rules tab prints it. Break counts are computed on read. */
export type RuleCheckKind = "files" | "commands" | "required_tool";
export type RuleBreakAction = "send_back" | "refuse" | "ask" | "record";

/** Somewhere a rule or check does not hold: a CLI, or `chat`. */
export interface AgentRuleGap {
  adapter: string;
  reason: string;
}

/** What the rule-check form sends. */
export interface AgentRuleCheckBody {
  text: string;
  kind: RuleCheckKind;
  patterns: string[];
  exceptions: string[];
  on_break: RuleBreakAction;
  every_agent: boolean;
}

/** The operator's check on a rule, off ones included. */
export interface AgentRuleCheck extends Omit<AgentRuleCheckBody, "text"> {
  enabled: boolean;
  /** Why it cannot be read; empty when it can. */
  problem: string;
}

export interface AgentRuleRow {
  id: string;
  text: string;
  stopped_by: string;
  broken_label: string;
  broken_count?: number;
  measured_count?: number;
  source_kind?: string;
  guard_key?: string;
  reviewer_only?: boolean;
  fallback_gaps?: AgentRuleGap[];
  /** Whether a check can go on it: false for a guard or folder limit the server holds. */
  editable?: boolean;
  check?: AgentRuleCheck | null;
}

export interface AgentRulesPayload {
  own_rules: AgentRuleRow[];
  every_agent_rules: AgentRuleRow[];
  /** Ended runs no count here covers, because what they did is not recorded yet. */
  unmeasured_runs?: number;
  /** Where a check of each kind would not hold for this agent. */
  check_gaps?: Record<RuleCheckKind, AgentRuleGap[]>;
}

/** One ended run the matcher marked as a break of a rule. */
export interface AgentRuleBreakRun {
  run_id: string;
  run_code: string;
  finished_at: string;
  did: string;
  href: string | null;
  link_label: string | null;
}

export interface AgentRuleBreaksPayload {
  runs: AgentRuleBreakRun[];
}

/** A rule another agent, or this agent's prompt, already has. */
export interface AgentRuleChoice {
  text: string;
  /** Who has it, by name; empty for one from this agent's prompt. */
  agents: string[];
  check: AgentRuleCheck | null;
}

export interface AgentRuleChoices {
  in_prompt: AgentRuleChoice[];
  on_other_agents: AgentRuleChoice[];
}

export interface AgentRuleAdded {
  rule: AgentRuleRow;
  /** The version that wrote it into the prompt; null when the prompt had it. */
  prompt_version: number | null;
}

/** What a check would have caught among past runs. */
export interface AgentRuleTried extends AgentRuleBreaksPayload {
  /** Runs that left a record to judge it by: 0 is "not measured", not "never". */
  measured_count: number;
  ended_count: number;
  /** How many of the newest ended runs were read. */
  read_count: number;
  /** Of those read, how many no answer covers: what they did is not recorded yet. */
  unmeasured_runs?: number;
}

/** Unstopped-break counts keyed by agent slug, for the agents index. */
export interface AgentRuleBreakIndex {
  /** By agent slug; null for an agent with ended runs, none of them measured. */
  breaks: Record<string, number | null>;
  /** Ended runs no count here covers, because what they did is not recorded yet. */
  unmeasured_runs: number;
}
