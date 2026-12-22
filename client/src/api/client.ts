import { baxterChatArchiveQuery, baxterChatSessionsPath } from "../lib/chatScope";
import type { ChatThinkingFrame } from "../lib/chatThinkingSocket";
import { request } from "./http";
import { initiativeApi } from "./initiativeApi";
import { memoryApi } from "./memoryApi";
import { referenceAreasApi } from "./referenceAreasApi";
import { referenceResearchApi } from "./referenceResearchApi";
import { referenceLibraryApi } from "./referenceLibraryApi";
import { operatorQuestionApi } from "./operatorQuestionApi";
import { ticketEdgeApi } from "./ticketEdgeApi";
import { ticketLandingApi } from "./ticketLandingApi";
import { ticketCriteriaApi } from "./ticketCriteriaApi";
import { autoDecisionApi } from "./autoDecisionApi";
import { ticketPullRequestApi } from "./ticketPullRequestApi";
import type { ApprovalHistoryItem, ApprovalResolutionAction, BaxterChatThreadMode } from "./chatTypes";
import type { GatePresets } from "./gatePresetTypes";
import type { RepositoryProbe, WorkspaceRepositoryCreated } from "./workspaceRepositoryTypes";

export { API_BASE, ApiError } from "./http";


export type * from "./types";
export type {
  InitiativeDraft,
  InitiativeSuggestion,
  InitiativeSuggestionSet,
  SuggestedItem,
  InitiativeMilestone,
  InitiativePlan,
  InitiativeView,
  MilestoneSchedule,
  PlannerSnapshot,
  ScheduleProposal,
  AutopilotTicketRef,
  SubtreeAutopilot,
  StartWorkOutcome,
  StartWorkStatus,
} from "./initiativeApi";
export type * from "./memoryApi";
export type * from "./referenceAreasApi";
export type * from "./referenceResearchApi";
export type * from "./referenceLibraryApi";
import type {
  FallbackChainEntry,
  FallbackChainState,
  WorkflowReassignmentPreview,
  BlockedOn,
  TicketState,
  StageStatus,
  WorkItemType,
  TicketStatusSummary,
  TicketSummary,
  TicketTreeNode,
  TicketDetail,
  ValidationReference,
  ExternalHarness,
  ExternalHarnessPrompt,
  CalendarEventView,
  WorkspaceSummary,
  RuntimeOptions,
  WorkspaceRuntimeSettings,
  WorkflowTemplateSummary,
  WorkspaceCreateRequest,
  WorkspaceCreateResponse,
  EditorBrowseResponse,
  EditorChangesResponse,
  EditorRefsResponse,
  EditorFileResponse,
  BrowseDirectoryResponse,
  BrowseImportDirectoryResponse,
  MemoryConfigSettings,
  MemoryStatus,
  MemoryConfigResponse,
  OrchestrationProfileView,
  GatesConfigUpdate,
  GateTestReport,
  GitAutomationView,
  WorkspaceWorkflow,
  Approval,
  BaxterChatMessagePage,
  BaxterChatSessionSummary,
  BaxterChatSnapshot,
  ChatAttachment,
  TriageSendResult,
  TriageSnapshot,
  StudioAgent,
  StudioAgentUpdateBody,
  StudioAgentVersion,
  StudioMcpToolGuide,
  StudioExitActionRequirementCatalog,
  StudioAgentPreview,
  StudioDefaults,
  AgentRunRecord,
  AgentRunStats,
  WorkflowUsageStats,
  StudioGeneratedAgent,
  StudioGeneratedWorkflow,
  StudioWorkflowStage,
  MonitorFinding,
  StudioWorkflow,
  StudioWorkflowDrift,
  TicketHistoryEvent,
  StudioWorkflowVersion,
  WorkflowTransition,
  CreateTicketRequest,
  TicketImportFile,
  TicketImportItem,
  TicketImportPreviewResponse,
  TicketImportResult,
  TicketStudioCommitResult,
  TicketStudioDraftItem,
  TicketStudioSession,
  TicketStudioSurveyFinding,
  ReferenceRepo,
  UsageSnapshot,
  CIStatusResponse,
  DoneTicketShipResponse,
  ReloadStatus,
  RunLog,
  RunMessagesPayload,
  BtwExchange,
  RunMessage,
  TicketLedger,
  TicketArtifactItem,
  TicketArtifactsFeed,
  HandoffFeed,
  McpServerInput,
  McpPolicy,
  McpTelemetry,
  McpServerView,
} from "./types";
import type { TokenTrend, TokenTrendQuery } from "./usageTypes";


function ticketQuery(params?: {
  workspace?: string;
  state?: TicketState | TicketState[];
  work_item_type?: WorkItemType | WorkItemType[];
  parent_ticket_id?: string;
  ancestor_ticket_id?: string;
  roots_only?: boolean;
  milestone?: string;
  search?: string;
  include_members?: boolean;
  blocked_on?: BlockedOn[];
  limit?: number;
  offset?: number;
}) {
  const q = new URLSearchParams();
  if (params?.workspace) q.set("workspace", params.workspace);
  const states = params?.state
    ? Array.isArray(params.state)
      ? params.state
      : [params.state]
    : [];
  for (const state of states) q.append("state", state);
  for (const answer of params?.blocked_on ?? []) q.append("blocked_on", answer);
  const workItemTypes = params?.work_item_type
    ? Array.isArray(params.work_item_type)
      ? params.work_item_type
      : [params.work_item_type]
    : [];
  for (const workItemType of workItemTypes) q.append("work_item_type", workItemType);
  if (params?.parent_ticket_id) q.set("parent_ticket_id", params.parent_ticket_id);
  if (params?.ancestor_ticket_id) q.set("ancestor_ticket_id", params.ancestor_ticket_id);
  if (params?.roots_only) q.set("roots_only", "true");
  if (params?.milestone) q.set("milestone", params.milestone);
  if (params?.search) q.set("search", params.search);
  if (params?.include_members) q.set("include_members", "true");
  if (params?.limit !== undefined) q.set("limit", String(params.limit));
  if (params?.offset !== undefined) q.set("offset", String(params.offset));
  const suffix = q.toString() ? `?${q}` : "";
  return suffix;
}

export const api = {
  reloadStatus: (workspace: string) =>
    request<ReloadStatus>(`/api/system/reload?workspace=${encodeURIComponent(workspace)}`),
  reloadServer: (workspace: string) =>
    request<{ triggered: boolean; at: string }>(
      `/api/system/reload?workspace=${encodeURIComponent(workspace)}`,
      { method: "POST" },
    ),
  /** Pause / resume / cancel one queued run. Goes through `request`, so a 4xx
   *  or 5xx becomes an ApiError carrying the server's `detail` — a raw fetch
   *  resolves on those, which is how a bulk action once reported no failures. */
  queueRunAction: (runId: string, action: string) =>
    request<unknown>(`/api/parallel/queue/${encodeURIComponent(runId)}/${encodeURIComponent(action)}`, {
      method: "POST",
    }),
  health: () => request<unknown>("/health"),
  workspaces: () => request<WorkspaceSummary[]>("/api/workspaces"),
  createWorkspace: (body: WorkspaceCreateRequest) =>
    request<WorkspaceCreateResponse>("/api/workspaces", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  probeRepository: (path: string) =>
    request<RepositoryProbe>(`/api/workspaces/repository-probe?path=${encodeURIComponent(path)}`),
  createWorkspaceRepository: (slug: string) =>
    request<WorkspaceRepositoryCreated>(`/api/workspaces/${encodeURIComponent(slug)}/repository`, {
      method: "POST",
    }),
  archiveWorkspace: (slug: string) =>
    request<WorkspaceSummary>(`/api/workspaces/${encodeURIComponent(slug)}/archive`, { method: "POST" }),
  restoreWorkspace: (slug: string) =>
    request<WorkspaceSummary>(`/api/workspaces/${encodeURIComponent(slug)}/restore`, { method: "POST" }),
  browseDirectory: (path?: string) => {
    const q = path ? `?path=${encodeURIComponent(path)}` : "";
    return request<BrowseDirectoryResponse>(`/api/system/browse${q}`);
  },
  browseImportDirectory: (path?: string) => {
    const q = path ? `?path=${encodeURIComponent(path)}` : "";
    return request<BrowseImportDirectoryResponse>(`/api/system/browse-import${q}`);
  },
  workspaceWorkflow: (slug: string) => request<WorkspaceWorkflow>(`/api/workspaces/${slug}/workflow`),
  workflowTemplates: () => request<WorkflowTemplateSummary[]>("/api/workflows/templates"),
  setWorkspaceTemplate: (slug: string, workflow_template_slug: string) =>
    request(`/api/workspaces/${slug}/workflow`, {
      method: "PATCH",
      body: JSON.stringify({ workflow_template_slug }),
    }),
  /** `ticket` resolves `effective` for that ticket's runs: its own pin over its own workspace. */
  runtimeOptions: (params?: { workspace?: string; lmstudio_base_url?: string; ticket?: string }) => {
    const query = new URLSearchParams();
    if (params && typeof params === "object" && !Array.isArray(params)) {
      if (typeof params.workspace === "string" && params.workspace) {
        query.set("workspace", params.workspace);
      }
      if (typeof params.ticket === "string" && params.ticket) {
        query.set("ticket", params.ticket);
      }
      if (typeof params.lmstudio_base_url === "string" && params.lmstudio_base_url) {
        query.set("lmstudio_base_url", params.lmstudio_base_url);
      }
    }
    const suffix = query.toString() ? `?${query}` : "";
    return request<RuntimeOptions>(`/api/workspaces/runtime-options${suffix}`);
  },
  workspaceRuntime: (slug: string) =>
    request<WorkspaceRuntimeSettings>(`/api/workspaces/${slug}/runtime`),
  setWorkspaceRuntime: (slug: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`/api/workspaces/${slug}/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  fallbackChain: (slug: string) =>
    request<FallbackChainState>(`/api/workspaces/${encodeURIComponent(slug)}/fallback-chain`),
  setFallbackChain: (slug: string, entries: FallbackChainEntry[]) =>
    request<FallbackChainState>(`/api/workspaces/${encodeURIComponent(slug)}/fallback-chain`, {
      method: "PUT",
      body: JSON.stringify({ entries }),
    }),
  clearProviderUnavailable: (slug: string, adapter: string) =>
    request<FallbackChainState>(
      `/api/workspaces/${encodeURIComponent(slug)}/provider-unavailability/${encodeURIComponent(adapter)}`,
      { method: "DELETE" },
    ),
  /** The most recent runs, newest first; `limit` defaults to the server's 50 (max 200). */
  runs: (ticketId?: string, limit?: number) => {
    const params = new URLSearchParams();
    if (ticketId) params.set("ticket_id", ticketId);
    if (limit !== undefined) params.set("limit", String(limit));
    const query = params.toString();
    const q = query ? `?${query}` : "";
    return request<
      {
        id: string;
        run_code: string;
        ticket_id?: string;
        ticket_title?: string;
        ticket_external_id?: string;
        status: string;
        // Bounded to COMMAND_PREVIEW_CHARS server-side and ellipsised when cut:
        // unbounded, it was 2.6 MB of this endpoint's 2.7 MB. `api.run(id)` has
        // the full text.
        command: string;
        agent_id: string;
        stage_key: string;
        workspace_id?: string;
        stdout?: string;
        stderr?: string;
        /** ISO UTC; a run that never started still has `created_at`. */
        created_at?: string | null;
        started_at?: string | null;
        finished_at?: string | null;
      }[]
    >(`/api/runs${q}`);
  },
  run: (runId: string) =>
    request<{
      id: string;
      run_code: string;
      status: string;
      command: string;
      agent_id: string;
      stage_key: string;
      workspace_id: string;
      stdout: string;
      stderr: string;
    }>(`/api/runs/${runId}`),
  runLog: (runId: string) => request<RunLog>(`/api/runs/${runId}/log`),

  mcpServers: () => request<McpServerView[]>("/api/mcp-servers"),
  mcpTelemetry: () => request<McpTelemetry>("/api/mcp-servers/telemetry"),
  mcpPolicy: () => request<McpPolicy>("/api/mcp-servers/policy"),
  checkMcpServerHealth: (id: string) =>
    request<McpServerView>(`/api/mcp-servers/${id}/health-check`, { method: "POST" }),
  createMcpServer: (body: McpServerInput) =>
    request<McpServerView>("/api/mcp-servers", { method: "POST", body: JSON.stringify(body) }),
  updateMcpServer: (id: string, body: Partial<McpServerInput>) =>
    request<McpServerView>(`/api/mcp-servers/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteMcpServer: (id: string) =>
    request<{ deleted: string }>(`/api/mcp-servers/${id}`, { method: "DELETE" }),
  ticketLedger: (ticketId: string) =>
    request<TicketLedger>(`/api/tickets/${ticketId}/ledger`),
  ticketArtifacts: (ticketId: string) =>
    request<TicketArtifactsFeed>(`/api/tickets/${ticketId}/artifacts`),
  /** One artifact with the whole of its content — the feed's rows are bounded. */
  ticketArtifact: (ticketId: string, artifactId: string) =>
    request<TicketArtifactItem>(`/api/tickets/${ticketId}/artifacts/${artifactId}`),
  /** Newest first: one ticket's handoffs, one workspace's, or (neither given) every workspace's; `q` narrows by agent or ticket. */
  handoffs: (scope: { ticketId?: string | null; workspace?: string; q?: string }) => {
    const q = new URLSearchParams();
    if (scope.ticketId) q.set("ticket_id", scope.ticketId);
    else if (scope.workspace) q.set("workspace", scope.workspace);
    // Searched across the whole scope on the server, not over the page it returns.
    if (scope.q) q.set("q", scope.q);
    const query = q.toString();
    return request<HandoffFeed>(`/api/handoffs${query ? `?${query}` : ""}`);
  },
  runMessages: (runId: string) =>
    request<RunMessagesPayload>(`/api/runs/${runId}/messages`),
  sendRunMessage: (runId: string, content: string) =>
    request<RunMessage>(`/api/runs/${runId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  tickets: (params?: {
    workspace?: string;
    state?: TicketState | TicketState[];
    work_item_type?: WorkItemType | WorkItemType[];
    parent_ticket_id?: string;
    /** Every level below this ticket, across workspaces — an initiative's board. */
    ancestor_ticket_id?: string;
    roots_only?: boolean;
    search?: string;
    /** Only tickets waiting on this: a person, other tickets, or an agent. */
    blocked_on?: BlockedOn[];
    /** Opt-in page size. Unset returns the whole filtered set, as before. */
    limit?: number;
    /** Only meaningful with `limit`; the API rejects it on its own. */
    offset?: number;
  }) => request<TicketSummary[]>(`/api/tickets${ticketQuery(params)}`),
  ticketStatusSummary: (workspace?: string) =>
    request<TicketStatusSummary>(
      `/api/tickets/status-summary${workspace ? `?workspace=${encodeURIComponent(workspace)}` : ""}`,
    ),
  doneTicketShip: (workspace?: string) =>
    request<DoneTicketShipResponse>(
      `/api/done-ticket-ship${workspace ? `?workspace=${encodeURIComponent(workspace)}` : ""}`,
    ),
  ticketTree: (params?: {
    workspace?: string;
    state?: TicketState | TicketState[];
    work_item_type?: WorkItemType | WorkItemType[];
    search?: string;
    /** List initiative members under their initiative too (`member_link` copies). */
    include_members?: boolean;
    blocked_on?: BlockedOn[];
    /** Only what sits below this ticket, anchored under it. */
    ancestor_ticket_id?: string;
  }) => request<TicketTreeNode[]>(`/api/tickets/tree${ticketQuery(params)}`),
  ticket: (id: string) => request<TicketDetail>(`/api/tickets/${id}`),
  stopTicket: (id: string) =>
    request<TicketDetail>(`/api/tickets/${id}/stop`, { method: "POST" }),
  cancelRun: (runId: string) =>
    request<{
      id: string;
      status: string;
      cancel_requested_at: string | null;
      refusal: string;
    }>(`/api/runs/${runId}/cancel`, {
      method: "POST",
    }),
  calendarEvents: (slug: string, params?: { from?: string; to?: string }) => {
    const q = new URLSearchParams();
    if (params?.from) q.set("from", params.from);
    if (params?.to) q.set("to", params.to);
    const qs = q.toString();
    return request<CalendarEventView[]>(
      `/api/workspaces/${encodeURIComponent(slug)}/calendar/events${qs ? `?${qs}` : ""}`,
    );
  },
  createTicket: (body: CreateTicketRequest) =>
    request<TicketDetail>("/api/tickets", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  previewTicketImport: (body: { workspace_slug: string; files: TicketImportFile[] }) =>
    request<TicketImportPreviewResponse>("/api/tickets/import/preview", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  previewTicketImportPaths: (body: {
    workspace_slug: string;
    file_paths: string[];
    /** The directory the picker was browsing, so the server can answer `source_relative_path`. */
    browse_root?: string;
  }) =>
    request<TicketImportPreviewResponse>("/api/tickets/import/preview-paths", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  importTickets: (body: {
    workspace_slug: string;
    tickets: TicketImportItem[];
    /** Default parent for items carrying none of their own; never an override. */
    parent_external_id?: string;
  }) =>
    request<TicketImportResult>("/api/tickets/import", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /**
   * Set or clear a piece's conceptual flag — the recorded "resolved" moment.
   *
   * Clearing is refused (400) unless the piece has criteria, identified
   * prerequisites, an estimate inside its own range, and a validation
   * reference showing the approach was tried or built; on success the estimate
   * is snapshotted as the piece's baseline. Re-setting the flag needs a written
   * reason, because a scope sliding back is a decision and not a no-op. Each
   * transition is one domain event on the ticket's history.
   */
  setTicketConceptual: (
    id: string,
    body: {
      is_conceptual: boolean;
      /** Clearing only: what shows the approach was tried or built. */
      validation_reference?: ValidationReference;
      /** Clearing only: the point inside the piece's range to keep as its baseline. */
      baseline_estimate_cycles?: number;
      /** Re-setting only: why the scope slid back. */
      reason?: string;
    },
  ) =>
    request<TicketDetail>(`/api/tickets/${id}/conceptual`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateTicket: (
    id: string,
    body: {
      title?: string;
      description?: string;
      acceptance_criteria?: string[];
      /** The id each of `acceptance_criteria` was read with ("" for a new one). */
      acceptance_criterion_ids?: string[];
      /** Replaces which criteria are checked off; text not among the criteria is dropped. */
      checked_acceptance_criteria?: string[];
      /** Replaces the stored tags; omit to leave them alone, [] to clear them. */
      tags?: string[];
      state?: TicketState;
      /** What the ticket waits for: required with state "parked"; alone on a parked
       * ticket it replaces the wait. */
      wait_reason?: string;
      /** With wait_reason: the day to look again, ISO date or date-time, still ahead. */
      wake_at?: string;
      /** With wait_reason: the ticket it waits for (UUID or external id). */
      waits_for?: string;
      /** With wait_reason: date, ticket, person or external; defaults from the rest. */
      wait_kind?: "date" | "ticket" | "person" | "external";
      priority?: number;
      workflow_stage_key?: string;
      workflow_stage_status?: StageStatus;
      workflow_template_slug?: string;
      branch?: string;
      compatibility_posture?: string;
      stage_key?: string;
      stage_status?: StageStatus;
      stage_updates?: Record<string, StageStatus>;
      auto_state?: boolean;
      /** Reparent; "" detaches (legal only for a milestone). */
      parent_ticket_id?: string;
      /** Opt-in compare-and-swap: the revision this edit was based on. Omit for
       * last-write-wins, which is what every system writer does. A mismatch is
       * refused with a 409 carrying the stored revision. */
      expected_revision?: number;
    },
  ) =>
    request<TicketDetail>(`/api/tickets/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteTicket: (id: string) =>
    request<{ ok: boolean }>(`/api/tickets/${id}`, { method: "DELETE" }),
  orchestrationProfile: (slug: string) =>
    request<OrchestrationProfileView>(`/api/orchestration/workspaces/${slug}/profile`),
  updateWorkspaceGates: (slug: string, body: GatesConfigUpdate) =>
    request<OrchestrationProfileView>(`/api/orchestration/workspaces/${slug}/profile/gates`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  gatePresetsForPath: (path: string) => request<GatePresets>(`/api/gate-presets?path=${encodeURIComponent(path)}`),
  gatePresetsForWorkspace: (slug: string) =>
    request<GatePresets>(`/api/gate-presets/workspaces/${encodeURIComponent(slug)}`),
  testWorkspaceGates: (
    slug: string,
    body: { commands: string[]; from_stage?: string; to_stage?: string },
  ) =>
    request<GateTestReport>(`/api/orchestration/workspaces/${slug}/profile/gates/test`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  gitAutomation: (slug: string) =>
    request<GitAutomationView>(`/api/orchestration/workspaces/${slug}/profile/git`),
  updateGitAutomation: (slug: string, body: GitAutomationView) =>
    request<GitAutomationView>(`/api/orchestration/workspaces/${slug}/profile/git`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  startRun: (
    id: string,
    options?: {
      stage_key?: string;
      auto_approve?: boolean;
      timeout_seconds?: number;
      /** Lane to run in; omit for whichever the pool picks. */
      slot_number?: number | null;
      /** Start it although it waits on prerequisites; recorded on its history. */
      ignore_prerequisites?: boolean;
    },
  ) =>
    request<TicketDetail>(`/api/tickets/${id}/start`, {
      method: "POST",
      body: JSON.stringify({
        manual: true,
        stage_key: options?.stage_key,
        auto_approve: options?.auto_approve,
        timeout_seconds: options?.timeout_seconds,
        slot_number: options?.slot_number ?? null,
        ignore_prerequisites: options?.ignore_prerequisites ?? false,
      }),
    }),
  buildTerminalHandoffCommand: (id: string, stageKey: string) =>
    request<{
      run_id: string;
      adapter: string;
      command: string;
      /** The tree the copied command will run in. */
      repo_path: string;
      /** The branch that tree was brought up to. */
      target_branch: string;
      /** Commits on `target_branch` the tree cannot see; 0 when it is current. */
      tree_behind: number;
      /** Non-empty when the tree could not be brought up to date, or not checked. */
      tree_warning: string;
    }>(
      `/api/tickets/${id}/terminal_handoff_command`,
      {
        method: "POST",
        body: JSON.stringify({ stage_key: stageKey }),
      },
    ),
  buildExternalHarnessPrompt: (id: string, harness: ExternalHarness) =>
    request<ExternalHarnessPrompt>(`/api/tickets/${id}/external_harness_prompt`, {
      method: "POST",
      body: JSON.stringify({ harness }),
    }),
  orchestrate: (
    id: string,
    body?: {
      max_stages?: number;
      stop_at_stage_key?: string;
      auto_approve?: boolean;
      /** Let the run sign off the design/plan gate itself; default on server-side. */
      approve_design_plans?: boolean;
      /** One repair turn on a harness/work block before asking a person; default on. */
      auto_repair?: boolean;
      timeout_seconds?: number;
      /** Lane to run in; omit for whichever the pool picks. */
      slot_number?: number | null;
      /** Start it although it waits on prerequisites; recorded on its history. */
      ignore_prerequisites?: boolean;
    },
  ) =>
    request<TicketDetail>(`/api/tickets/${id}/orchestrate`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),
  ...ticketEdgeApi,
  ...operatorQuestionApi,
  ...ticketPullRequestApi,
  ...ticketLandingApi,
  ...ticketCriteriaApi,
  ...autoDecisionApi,
  ...initiativeApi,
  ...memoryApi,
  ...referenceAreasApi,
  ...referenceResearchApi,
  ...referenceLibraryApi,
  openPr: (id: string) =>
    request<TicketDetail>(`/api/tickets/${id}/open-pr`, {
      method: "POST",
      body: "{}",
    }),
  commitPush: (id: string) =>
    request<TicketDetail>(`/api/tickets/${id}/commit-push`, {
      method: "POST",
      body: "{}",
    }),
  advance: (id: string) => request<TicketDetail>(`/api/tickets/${id}/advance`, { method: "POST", body: "{}" }),
  routeWorkflow: (
    id: string,
    body: {
      from_stage_key: string;
      outcome?: "pass" | "reject";
      next_stage_key?: string;
      next_agent?: string;
      blocking_issues?: string;
    },
  ) =>
    request<TicketDetail>(`/api/tickets/${id}/route-workflow`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  approvals: (ticketId?: string) =>
    request<Approval[]>(
      ticketId ? `/api/inbox/approvals?ticket_id=${encodeURIComponent(ticketId)}` : "/api/inbox/approvals",
    ),
  approvalHistory: (ticketId: string) =>
    request<ApprovalHistoryItem[]>(`/api/inbox/approvals/history?ticket_id=${encodeURIComponent(ticketId)}`),
  resolveApproval: (
    id: string,
    body: {
      action: ApprovalResolutionAction;
      answers?: Record<string, string | string[]>;
      response?: string;
      always_allow?: boolean;
      allow_for_ticket?: boolean;
      allow_for_stage?: boolean;
      route_to_stage_key?: string;
    },
  ) =>
    request(`/api/inbox/approvals/${id}`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  /**
   * Run a one-click prepared action. The server executes the committed script
   * the approval names — never the displayed command string — captures its
   * output as evidence, and clears the block when it succeeds.
   */
  runHumanAction: (id: string) =>
    request<{
      ok: boolean;
      exit_code: number;
      output?: string;
      error?: string;
      ticket_state: string;
    }>(`/api/inbox/approvals/${id}/run`, { method: "POST" }),
  triage: (ticketId: string) => request<TriageSnapshot>(`/api/tickets/${ticketId}/triage`),
  ticketAsides: (ticketId: string) =>
    request<{ exchanges: BtwExchange[] }>(`/api/tickets/${ticketId}/btw`),
  askAside: (ticketId: string, content: string) =>
    request<BtwExchange>(`/api/tickets/${ticketId}/btw`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  /** Put an answered-from-the-record aside to the running agent itself. */
  escalateAside: (ticketId: string, exchangeId: string) =>
    request<BtwExchange>(`/api/tickets/${ticketId}/btw/${exchangeId}/escalate`, {
      method: "POST",
    }),
  /** Take a dismissed aside off the thread. The row stays, marked. */
  deleteAside: (ticketId: string, exchangeId: string) =>
    request<{ id: string; deleted: boolean }>(
      `/api/tickets/${ticketId}/btw/${exchangeId}`,
      { method: "DELETE" },
    ),
  /** One turn's reasoning so far. Surface-agnostic — keyed by the active turn. */
  chatTurnThinking: (turnId: string) =>
    request<ChatThinkingFrame>(`/api/chat-turns/${encodeURIComponent(turnId)}/thinking`),
  setTriageRuntime: (ticketId: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`/api/tickets/${ticketId}/triage/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  setTicketRuntime: (ticketId: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`/api/tickets/${ticketId}/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  sendTriageMessage: (
    ticketId: string,
    content: string,
    options?: { auto_approve?: boolean; answers_question?: string; queue_if_busy?: boolean },
  ) =>
    request<TriageSendResult>(`/api/tickets/${ticketId}/triage/messages`, {
      method: "POST",
      body: JSON.stringify({
        content,
        auto_approve: options?.auto_approve ?? false,
        answers_question: options?.answers_question ?? null,
        queue_if_busy: options?.queue_if_busy ?? false,
      }),
    }),
  /**
   * Settle the in-flight triage turn so the composer unlocks.
   *
   * Not `stopTicket`: that stops the ticket's workflow stage. A triage turn is a
   * side channel on the same ticket, and stopping one must not advance the other.
   */
  stopTriageTurn: (ticketId: string) =>
    request<TriageSnapshot>(`/api/tickets/${ticketId}/triage/stop`, { method: "POST" }),
  // Every Baxter chat endpoint takes a chat *scope* key (see `lib/chatScope`):
  // a workspace slug, or one of the global archives.
  baxterChatSessions: (scope: string) =>
    request<BaxterChatSessionSummary[]>(
      `${baxterChatSessionsPath(scope)}${baxterChatArchiveQuery(scope)}`,
    ),
  baxterChatSession: (scope: string, sessionId: string) =>
    request<BaxterChatSnapshot>(`${baxterChatSessionsPath(scope)}/${sessionId}`),
  /** The page of settled messages just older than `before`, a thread's message id. */
  baxterChatMessagesBefore: (scope: string, sessionId: string, before: string) =>
    request<BaxterChatMessagePage>(
      `${baxterChatSessionsPath(scope)}/${sessionId}/messages?${new URLSearchParams({ before })}`,
    ),
  /** `workspaceSlugs` focuses the new thread on those workspaces in the same request. */
  createBaxterChatSession: (scope: string, title = "", workspaceSlugs: string[] = []) =>
    request<BaxterChatSnapshot>(
      `${baxterChatSessionsPath(scope)}${baxterChatArchiveQuery(scope)}`,
      {
        method: "POST",
        body: JSON.stringify(
          workspaceSlugs.length ? { title, workspace_slugs: workspaceSlugs } : { title },
        ),
      },
    ),
  renameBaxterChatSession: (scope: string, sessionId: string, title: string) =>
    request<BaxterChatSnapshot>(`${baxterChatSessionsPath(scope)}/${sessionId}`, {
      method: "PATCH",
      body: JSON.stringify({ title }),
    }),
  /** `confirmUnpublished` answers the 409 a thread whose branch holds unlanded commits returns. */
  deleteBaxterChatSession: (scope: string, sessionId: string, confirmUnpublished = false) =>
    request<{ deleted: string }>(
      `${baxterChatSessionsPath(scope)}/${sessionId}${confirmUnpublished ? "?confirm_unpublished=true" : ""}`,
      { method: "DELETE" },
    ),
  /** Switch a thread between general and research; its next turn gets that mode's tools. */
  setBaxterChatMode: (scope: string, sessionId: string, mode: BaxterChatThreadMode) =>
    request<BaxterChatSnapshot>(`${baxterChatSessionsPath(scope)}/${sessionId}/mode`, {
      method: "PUT",
      body: JSON.stringify({ mode }),
    }),
  setBaxterChatRuntime: (scope: string, sessionId: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`${baxterChatSessionsPath(scope)}/${sessionId}/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  /** Accepted, not answered: the reply lands on the thread and arrives by polling. */
  sendBaxterChatMessage: (
    scope: string,
    sessionId: string,
    content: string,
    skill = "",
    attachmentIds: string[] = [],
    answersQuestion?: string,
    queueIfBusy = false,
  ) =>
    request<BaxterChatSnapshot>(`${baxterChatSessionsPath(scope)}/${sessionId}/messages`, {
      method: "POST",
      body: JSON.stringify({
        content,
        skill,
        attachment_ids: attachmentIds,
        answers_question: answersQuestion ?? null,
        queue_if_busy: queueIfBusy,
      }),
    }),
  /** Store one file for the next turn in this conversation. */
  uploadBaxterChatAttachment: (scope: string, sessionId: string, file: File) => {
    const body = new FormData();
    body.append("file", file, file.name);
    return request<ChatAttachment>(`${baxterChatSessionsPath(scope)}/${sessionId}/attachments`, {
      method: "POST",
      body,
    });
  },
  /** Settles the pending turn immediately so the composer unlocks. */
  stopBaxterChatTurn: (scope: string, sessionId: string) =>
    request<BaxterChatSnapshot>(`${baxterChatSessionsPath(scope)}/${sessionId}/stop`, {
      method: "POST",
    }),
  skills: () => request<string[]>("/api/agents/skills"),
  studioMcpTools: () => request<string[]>("/api/studio/mcp-tools"),
  studioMcpToolGuides: () => request<StudioMcpToolGuide[]>("/api/studio/mcp-tool-guides"),
  studioExitActionRequirements: () =>
    request<StudioExitActionRequirementCatalog>("/api/studio/exit-action-requirements"),
  studioDefaults: () => request<StudioDefaults>("/api/studio/defaults"),
  previewStudioAgent: (body: Partial<StudioAgent> & { name: string }) =>
    request<StudioAgentPreview>("/api/studio/agents/preview", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  generateStudioAgent: (description: string) =>
    request<StudioGeneratedAgent>("/api/studio/agents/generate", {
      method: "POST",
      body: JSON.stringify({ description }),
    }),
  studioAgents: () => request<StudioAgent[]>("/api/studio/agents"),
  studioAgentRunStats: () => request<AgentRunStats[]>("/api/studio/agent-run-stats"),
  studioAgentRunRecord: (agentId: string) =>
    request<AgentRunRecord>(`/api/studio/agent-runs/${encodeURIComponent(agentId)}`),
  studioWorkflowUsage: () => request<WorkflowUsageStats[]>("/api/studio/workflow-usage"),
  studioAgent: (slug: string) => request<StudioAgent>(`/api/studio/agents/${slug}`),
  createStudioAgent: (body: Partial<StudioAgent> & { slug: string; name: string }) =>
    request<StudioAgent>("/api/studio/agents", { method: "POST", body: JSON.stringify(body) }),
  updateStudioAgent: (slug: string, body: StudioAgentUpdateBody) =>
    request<StudioAgent>(`/api/studio/agents/${slug}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteStudioAgent: (slug: string) =>
    request<{ ok: boolean }>(`/api/studio/agents/${slug}`, { method: "DELETE" }),
  studioAgentVersions: (slug: string) =>
    request<StudioAgentVersion[]>(`/api/studio/agents/${slug}/versions`),
  studioAgentVersion: (slug: string, version: number) =>
    request<StudioAgentVersion>(`/api/studio/agents/${slug}/versions/${version}`),
  restoreStudioAgentVersion: (slug: string, version: number) =>
    request<StudioAgent>(`/api/studio/agents/${slug}/versions/${version}/restore`, {
      method: "POST",
    }),
  previewWorkflowReassignment: (ticketId: string, templateSlug: string) =>
    request<WorkflowReassignmentPreview>(
      `/api/tickets/${ticketId}/workflow-reassignment?template_slug=${encodeURIComponent(templateSlug)}`,
    ),
  studioWorkflows: () => request<StudioWorkflow[]>("/api/studio/workflows"),
  generateStudioWorkflow: (description: string) =>
    request<StudioGeneratedWorkflow>("/api/studio/workflows/generate", {
      method: "POST",
      body: JSON.stringify({ description }),
    }),
  studioWorkflow: (slug: string) => request<StudioWorkflow>(`/api/studio/workflows/${slug}`),
  createStudioWorkflow: (body: {
    slug: string;
    name: string;
    description?: string;
    stages: StudioWorkflowStage[];
    transitions?: WorkflowTransition[];
    gate_commands?: string[];
  }) => request<StudioWorkflow>("/api/studio/workflows", { method: "POST", body: JSON.stringify(body) }),
  updateStudioWorkflow: (
    slug: string,
    body: Partial<{
      name: string;
      description: string;
      stages: StudioWorkflowStage[];
      transitions: WorkflowTransition[];
      /** Replaces the workflow's own gate commands; omitted, they are kept. */
      gate_commands: string[];
    }>,
  ) =>
    request<StudioWorkflow>(`/api/studio/workflows/${slug}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteStudioWorkflow: (slug: string) =>
    request<{ ok: boolean }>(`/api/studio/workflows/${slug}`, { method: "DELETE" }),
  publishStudioWorkflow: (slug: string, confirmStageRemoval = false) =>
    request<StudioWorkflow>(
      `/api/studio/workflows/${slug}/publish?confirm_stage_removal=${confirmStageRemoval}`,
      { method: "POST" },
    ),
  ticketHistory: (ticketId: string) =>
    request<TicketHistoryEvent[]>(`/api/events/ticket/${ticketId}/history`),
  /**
   * Every current finding when `ticketId` is omitted, that ticket's when it is
   * not. The param is left off entirely rather than sent empty: the endpoint
   * treats a present-but-empty `ticket_id` as a filter it cannot apply and
   * returns a half-answer.
   */
  monitorFindings: (ticketId?: string) =>
    request<MonitorFinding[]>(
      ticketId
        ? `/api/monitor/findings?ticket_id=${encodeURIComponent(ticketId)}`
        : "/api/monitor/findings",
    ),
  studioWorkflowDrift: (slug: string) =>
    request<StudioWorkflowDrift>(`/api/studio/workflows/${slug}/drift`),
  studioWorkflowVersions: (slug: string) =>
    request<StudioWorkflowVersion[]>(`/api/studio/workflows/${slug}/versions`),
  studioWorkflowVersion: (slug: string, version: number) =>
    request<StudioWorkflowVersion>(`/api/studio/workflows/${slug}/versions/${version}`),
  restoreStudioWorkflowVersion: (slug: string, version: number) =>
    request<StudioWorkflow>(`/api/studio/workflows/${slug}/versions/${version}/restore`, {
      method: "POST",
    }),
  ticketStudioSessions: (workspace?: string) => {
    const q = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
    return request<TicketStudioSession[]>(`/api/ticket-studio/sessions${q}`);
  },
  createTicketStudioSession: (body: {
    workspace_slug: string;
    title: string;
    brief?: string;
    parent_ticket_id?: string | null;
    is_preview?: boolean;
    imported_tickets?: TicketImportItem[];
    reference_repo_ids?: string[];
  }) =>
    request<TicketStudioSession>("/api/ticket-studio/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  ticketStudioSession: (id: string) => request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}`),
  updateTicketStudioSession: (
    id: string,
    body: { title?: string; brief?: string; parent_ticket_id?: string | null },
  ) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteTicketStudioSession: (id: string) =>
    request<{ ok: boolean }>(`/api/ticket-studio/sessions/${id}`, { method: "DELETE" }),
  setTicketStudioRuntime: (id: string, body: WorkspaceRuntimeSettings) =>
    request<WorkspaceRuntimeSettings>(`/api/ticket-studio/sessions/${id}/runtime`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  updateTicketStudioDraft: (id: string, items: TicketStudioDraftItem[]) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/draft`, {
      method: "PATCH",
      body: JSON.stringify({ items }),
    }),
  sendTicketStudioMessage: (id: string, content: string) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  /**
   * `autoScope` bootstraps a new session: the server generates the breakdown
   * itself when the scoper has nothing to ask, so the chain survives a reload
   * that an await here would not.
   */
  requestTicketStudioClarifications: (id: string, autoScope = false) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/clarify`, {
      method: "POST",
      body: JSON.stringify({ auto_scope: autoScope }),
    }),
  saveTicketStudioClarifications: (id: string, answers: string[]) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/clarifications`, {
      method: "PATCH",
      body: JSON.stringify({ answers }),
    }),
  /**
   * Settle the in-flight scoper turn so the panel unlocks.
   *
   * A pending turn blocks every later one on the session, and the restart
   * reaper that would clear it only runs at boot — so without this a hung
   * model call makes the session unusable until the server is restarted.
   */
  stopTicketStudioTurn: (id: string) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/stop`, { method: "POST" }),
  generateTicketStudioScope: (id: string) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/scope`, { method: "POST" }),
  commitTicketStudioSession: (id: string) =>
    request<TicketStudioCommitResult>(`/api/ticket-studio/sessions/${id}/commit`, { method: "POST" }),
  referenceRepos: (workspace: string) =>
    request<ReferenceRepo[]>(`/api/reference-repos?workspace=${encodeURIComponent(workspace)}`),
  addReferenceRepo: (body: { workspace_slug: string; url: string; notes?: string }) =>
    request<ReferenceRepo>("/api/reference-repos", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  syncReferenceRepo: (id: string) =>
    request<ReferenceRepo>(`/api/reference-repos/${id}/sync`, { method: "POST" }),
  deleteReferenceRepo: (id: string, removeClone = false) =>
    request<{ ok: boolean }>(`/api/reference-repos/${id}?remove_clone=${removeClone}`, {
      method: "DELETE",
    }),
  setTicketStudioReferenceRepos: (id: string, referenceRepoIds: string[]) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/reference-repos`, {
      method: "PATCH",
      body: JSON.stringify({ reference_repo_ids: referenceRepoIds }),
    }),
  generateTicketStudioSurvey: (id: string) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/survey`, { method: "POST" }),
  saveTicketStudioSurvey: (id: string, findings: TicketStudioSurveyFinding[]) =>
    request<TicketStudioSession>(`/api/ticket-studio/sessions/${id}/survey`, {
      method: "PATCH",
      body: JSON.stringify({ findings }),
    }),
  usage: (refresh = false) =>
    request<UsageSnapshot>(`/api/usage${refresh ? "?refresh=true" : ""}`),
  tokenTrend: (query: TokenTrendQuery) => {
    const params = new URLSearchParams({ metric: query.metric });
    if (query.model) params.set("model", query.model);
    if (query.stage_key) params.set("stage_key", query.stage_key);
    return request<TokenTrend>(`/api/runs/usage/trend?${params.toString()}`);
  },
  memoryConfig: () => request<MemoryConfigResponse>("/api/memory/config"),
  setMemoryConfig: (body: MemoryConfigSettings) =>
    request<MemoryConfigResponse>("/api/memory/config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  memoryStatus: () => request<MemoryStatus>("/api/memory/status"),
  editorRefs: (slug: string, contextRoot?: string) => {
    const q = new URLSearchParams();
    if (contextRoot) q.set("context_root", contextRoot);
    const suffix = q.toString() ? `?${q}` : "";
    return request<EditorRefsResponse>(`/api/workspaces/${slug}/editor/refs${suffix}`);
  },
  editorCheckout: (slug: string, body: { branch?: string; worktree_path?: string }) =>
    request<EditorRefsResponse>(`/api/workspaces/${slug}/editor/checkout`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  editorBrowse: (slug: string, path?: string, contextRoot?: string) => {
    const q = new URLSearchParams();
    if (path) q.set("path", path);
    if (contextRoot) q.set("context_root", contextRoot);
    const suffix = q.toString() ? `?${q}` : "";
    return request<EditorBrowseResponse>(`/api/workspaces/${slug}/editor/browse${suffix}`);
  },
  editorChanges: (slug: string, contextRoot?: string) => {
    const q = new URLSearchParams();
    if (contextRoot) q.set("context_root", contextRoot);
    const suffix = q.toString() ? `?${q}` : "";
    return request<EditorChangesResponse>(`/api/workspaces/${slug}/editor/changes${suffix}`);
  },
  editorReadFile: (slug: string, path: string, contextRoot?: string) => {
    const q = new URLSearchParams({ path });
    if (contextRoot) q.set("context_root", contextRoot);
    return request<EditorFileResponse>(`/api/workspaces/${slug}/editor/file?${q}`);
  },
  editorWriteFile: (
    slug: string,
    body: { path: string; content: string; context_root?: string },
  ) =>
    request<{ path: string; saved: boolean; size: number }>(`/api/workspaces/${slug}/editor/file`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  ciStatus: (ticketId: string) => request<CIStatusResponse>(`/api/ci/status/${ticketId}`),
  triggerAutoFix: (ticketId: string) =>
    request<{ status: string; attempt_id?: string; attempt_number?: number; message?: string }>(
      `/api/ci/trigger-auto-fix/${ticketId}`,
      { method: "POST" },
    ),
  skipCICheck: (ticketId: string) =>
    request<{ status: string; message: string }>(`/api/ci/manual-override/${ticketId}`, {
      method: "POST",
    }),
};
