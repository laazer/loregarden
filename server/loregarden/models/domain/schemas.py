"""API request/response DTOs (non-table SQLModel schemas)."""

from datetime import datetime
from typing import Any

from loregarden.models.domain.block_kinds import AgentRetry, BlockedOn, BlockKind, WaitingReason
from loregarden.models.domain.cycle_schemas import PieceCyclesView
from loregarden.models.domain.enums import (
    CliTool,
    Delivery,
    DoctorCheck,
    DoctorStatus,
    EventType,
    ExternalHarness,
    GateOutcome,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RoleFileState,
    RunStatus,
    StageStatus,
    StructureArchetype,
    TicketActivity,
    TicketState,
    ToolGrantWarningCode,
    ToolPosture,
    VersionChange,
)
from loregarden.models.domain.enums_capacity import DockerFootprint
from loregarden.models.domain.enums_exit_actions import (
    ApprovalResolutionAction,
    ExitActionResolutionMode,
)
from loregarden.models.domain.mcp_health_enums import McpHealthOutcome
from loregarden.models.domain.review_surface_enums import VisualReviewSurface
from loregarden.models.domain.stage_input_enums import StageInput
from loregarden.models.domain.start_hold import StartHold, ValidationReference
from loregarden.models.domain.wait_tables import ParkWait
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.models.domain.work_kinds import WorkKind
from pydantic import ConfigDict, model_validator
from sqlmodel import Field, SQLModel

# --- API DTOs ---


class ClassifyRoute(SQLModel):
    languages: list[str] = Field(default_factory=list)
    specialties: list[str] = Field(default_factory=list)
    agent_id: str
    skill_name: str = ""
    default: bool = False
    # Stage this route branches to, so one template can carry several paths to
    # completion. Distinct from the agent-facing `next_stage_key`, which is
    # rework-only: this branch is declared by the template, not chosen by an agent.
    to_stage: str = ""


class ParallelAgentSpec(SQLModel):
    agent_id: str
    skill_name: str = ""
    #: Docker capacity this ONE LANE books, not its stage. Declared here rather
    #: than on the stage because a parallel stage's lanes do different work: a
    #: `review` stage whose `visual_qa` lane drives a browser would charge the
    #: same browser-sized grant to `architecture_reviewer`, `static_qa` and
    #: `security_reviewer`, which start no container — four times the real claim,
    #: and every review stage serialised behind it on a busy machine.
    #: `stage_docker_capacity._footprint_stage` prefers the member whose
    #: `agent_id` matches the run's.
    docker_footprint: DockerFootprint = DockerFootprint.NONE
    #: Explicit price, overriding the named size; see `WorkflowStageDef`.
    docker_cpus: float = 0.0
    docker_memory_mb: int = 0
    #: Repo-relative prefixes this lane is for. When non-empty, the lane is
    #: dispatched only if the ticket's recorded diff touches one of them, and
    #: recorded on the stage as skipped otherwise. Empty means always dispatched.
    #: See `services.review_dispatch`.
    dispatch_when_paths: list[str] = Field(default_factory=list)


from loregarden.models.domain.schemas_exit_actions import (  # noqa: E402
    ExitActionsStage,
    HumanRequiredExitAction,
)


class WorkflowStageDef(ExitActionsStage):
    key: str
    name: str
    agent_id: str = ""
    skill_name: str = ""
    optional: bool = False
    order: int = 0
    stage_type: str = "agent"  # agent | classify | gate | parallel
    classify_routes: list[ClassifyRoute] = Field(default_factory=list)
    parallel_agents: list[ParallelAgentSpec] = Field(default_factory=list)
    gate_commands: list[str] = Field(default_factory=list)
    # Evidence kinds this stage must produce for the current commit before it can
    # pass. Empty means unproven work advances, which is the old behaviour.
    required_evidence: list[str] = Field(default_factory=list)
    # What this stage must be given before its agent is spawned, the mirror of
    # `required_evidence`: checked by `services.stages.stage_readiness`, and a missing
    # one blocks the stage without spawning. Empty means no check, as before.
    required_inputs: list[StageInput] = Field(default_factory=list)
    # Ends the workflow when reached. Falls back to `key == "done"` for templates
    # authored before this flag existed, including version-pinned instances.
    terminal: bool = False
    # Condition under which this stage is passed over; see SKIP_CONDITIONS.
    skip_when: str = ""
    model: str = ""
    #: Docker capacity this stage books for the duration of its agent run.
    #: `NONE` — the default, and what every stage authored before this field
    #: existed decodes to — takes no lease at all and costs one enum comparison.
    #: Leasing for every stage would make the ceiling meaningless: most stages
    #: never start a container, and capacity held against nothing is capacity
    #: taken from the stages that do.
    docker_footprint: DockerFootprint = DockerFootprint.NONE
    #: Explicit price, overriding the named size. Both must be set, or neither;
    #: 0 means "use the footprint", the same "inherit" idiom `timeout_seconds`
    #: uses above.
    docker_cpus: float = 0.0
    docker_memory_mb: int = 0
    checklist: list[str] = Field(default_factory=list)
    # Template-authored instruction handed to this stage's agent. What the
    # workflow wants from this stage specifically, beyond what its role file
    # says — the seam that lets a duty move off a human gate and onto the stage
    # that should have been doing it.
    stage_brief: str = ""
    #: Seconds this stage's agent may run before it is killed, or 0 to inherit the
    #: run-wide budget. Measured across 1049 succeeded runs
    #: (lg-workflow-integrity-686): the spread between stages is structural, not
    #: incidental — `triage` has a median of 83s while `implement` has a p90 of
    #: 1989s and a max of 10801s. One budget cannot serve both, and at the 600s
    #: default 35% of `implement` runs that DID succeed would have been killed.
    #:
    #: Still a wall-clock bound, deliberately. Two of the recorded timeouts
    #: produced no output at all, and an agent producing nothing is exactly what
    #: a hard cap is for; this changes the size of the bound, not its existence.
    timeout_seconds: int = 0
    # Names a set of stages that are alternatives to one another: a backend and
    # a frontend implementation stage, where a given ticket needs one, the other,
    # or both. Empty means the stage stands alone. The invariant is only that a
    # non-empty group cannot end with every member pruned — there is no
    # exclusivity, because existing templates already run both members happily.
    #
    # It exists because group members must be `optional` to be prunable at all,
    # and `_derive_ticket_state` drops optional stages from the required set. So
    # pruning every member leaves nothing required unresolved, and the ticket
    # derives DONE having implemented nothing.
    alternative_group: str = ""
    # Names an AGENT group, unrelated to `alternative_group`: consecutive stages
    # with the same non-empty key run as one CLI run (one agent turn walks every
    # step in order), and their gates run once, combined, at the group's end.
    # Empty means the stage stands alone. `core/agent_groups.py` holds the rules;
    # `services/agent_group_validation.py` refuses a group that cannot be one run.
    agent_group: str = ""
    # Whether the agent named above is a DEFAULT that a routing hint may
    # override, rather than the template's final word. True for a stage whose
    # specialist is chosen per ticket — picking a backend or frontend
    # implementer is the whole job of such a stage.
    #
    # False is the safe default and the common case: a stage that names its own
    # agent keeps it. `next_agent` is sticky, and on a standalone start there is
    # no advance to refresh it, so it can still hold the PREVIOUS stage's agent —
    # which is how a stale hint once ran `learning` under `ac_gatekeeper`.
    agent_is_default: bool = False
    #: What this stage's `visual_qa` lane reviews. `WEB_PAGE` (the default)
    #: drives an instance of the ticket's workspace; `RENDERED_ASSET` reviews the
    #: images the change produces and `TERMINAL` a command's own output (its exit
    #: code and the bytes on each stream), where no instance or viewport applies.
    #: The template declares it so the lane cannot choose its own exemption from
    #: the browser; `services.visual_qa_result` holds a record that disagrees.
    review_surface: VisualReviewSurface = VisualReviewSurface.WEB_PAGE


class WorkflowStageView(SQLModel):
    key: str
    name: str
    status: StageStatus
    order: int = 0
    agent_id: str = ""
    skill_name: str = ""
    optional: bool = False
    note: str = ""
    stage_type: str = "agent"
    agents: list[ParallelAgentSpec] = Field(default_factory=list)
    model: str = ""
    #: See `WorkflowStageDef.agent_group`.
    agent_group: str = ""
    #: True on a group's last step: where the group's combined gate runs.
    gates_at_group_end: bool = False


class WorkflowTransitionView(SQLModel):
    model_config = ConfigDict(populate_by_name=True)

    from_stage: str = Field(validation_alias="from", serialization_alias="from")
    to: str
    when: str = "default"
    agent_id: str = ""


class WorkspaceRuntimeUpdate(SQLModel):
    cli_adapter: str = "default"
    claude_model: str = ""
    cursor_model: str = ""
    codex_model: str = ""
    lmstudio_base_url: str = ""
    lmstudio_model: str = ""
    lmstudio_max_iterations: int = 0
    opencode_model: str = ""
    claude_effort: str = ""
    cursor_effort: str = ""
    lmstudio_effort: str = ""
    opencode_effort: str = ""


class WorkspaceRuntimeSettings(SQLModel):
    cli_adapter: str = "default"
    claude_model: str = ""
    cursor_model: str = ""
    codex_model: str = ""
    lmstudio_base_url: str = ""
    lmstudio_model: str = ""
    lmstudio_max_iterations: int = 0
    opencode_model: str = ""
    claude_effort: str = ""
    cursor_effort: str = ""
    lmstudio_effort: str = ""
    opencode_effort: str = ""


class WaitingOnRef(SQLModel):
    """A ticket another one waits on, with what *it* waits on in turn."""

    id: str
    external_id: str
    title: str
    state: TicketState
    reason: WaitingReason
    blocked_on: BlockedOn | None = None
    #: Its workspace. A prerequisite in another workspace is not on the board
    #: you are looking at, so its id alone does not say where to find it.
    workspace_slug: str = ""


class TicketSummary(SQLModel):
    id: str
    external_id: str
    # The id this ticket was known by before the restructure. Carried so a
    # surface can still show, or be searched by, the id someone wrote down —
    # blank for anything created since.
    legacy_external_id: str = ""
    title: str
    state: TicketState
    priority: int
    workspace_slug: str
    workflow_stage_key: str
    workflow_stage_status: StageStatus
    workflow_stage_name: str = ""
    run_code: str = ""
    work_item_type: WorkItemType = WorkItemType.TASK
    parent_ticket_id: str | None = None
    milestone: str = ""
    branch: str = ""
    tags: list[str] = []
    child_count: int = 0
    #: The agent this ticket's current stage would dispatch, DERIVED at read
    #: time (`services.stage_agent_view`). Not `next_agent`: that is a pin,
    #: empty for most of a ticket's life, and reading it as a standing fact
    #: showed a stale or blank agent. `next_agent` keeps its meaning on the
    #: input side (CompleteStageRequest, RouteWorkflowRequest), where it is
    #: the pin write.
    current_stage_agent: str = ""
    #: Whether anything is executing on this ticket — orthogonal to ``state``.
    activity: TicketActivity = TicketActivity.IDLE
    stages: list[WorkflowStageView] = []
    #: Who can unblock it, when blocked — see `models.domain.block_kinds` (749).
    block_kind: BlockKind | None = None
    #: What it waits for, derived (`services.blocked_on`); None when it is not stuck.
    blocked_on: BlockedOn | None = None
    #: Who starts the re-run, when `blocked_on` is AGENT (`services.agent_retry`).
    agent_retry: AgentRetry | None = None
    #: The tickets it waits for: its blocked descendants, or unmet prerequisites.
    waiting_on: list[WaitingOnRef] = []
    #: The bottom of each unmet-prerequisite chain under it: what has to move
    #: first (`services.blocked_on.root_blockers_map`). Equal to the direct
    #: prerequisites when no chain is deeper than one.
    root_blockers: list[WaitingOnRef] = []
    #: Why this leaf will not be dispatched, derived (`services.runnable_readiness`).
    #: None when it is runnable AND when it is not a leaf — an assembly's own
    #: hold is `subtree_start_hold`. Never `StartHold(codes=[])`: the client
    #: renders nothing for an empty list, but that payload is a defect.
    start_hold: StartHold | None = None


class TicketStatusSummary(SQLModel):
    """The board in one row: how many tickets sit in each state, and how many
    of them are actually moving.

    The state counts and the activity counts are different axes over the same
    tickets, so they do not sum to each other. ``idle`` is the intersection the
    board could not previously show: in progress, with nothing running.
    """

    backlog: int = 0
    in_progress: int = 0
    blocked: int = 0
    #: Open, and waiting on a person rather than on the pipeline. Counted apart
    #: from `blocked` because parked work holds nothing up — this is the tally
    #: of what a human owes (lg-workflow-integrity-449).
    parked: int = 0
    done: int = 0
    wont_do: int = 0
    #: Across every open ticket, not only the in-progress ones — work can be
    #: dispatched straight from the backlog.
    running: int = 0
    awaiting: int = 0
    queued: int = 0
    #: In progress with no run, no queue entry, and nothing awaiting.
    idle: int = 0


class TicketTreeNode(SQLModel):
    id: str
    external_id: str
    title: str
    state: TicketState
    priority: int
    work_item_type: WorkItemType
    workspace_slug: str = ""
    workflow_stage_name: str = ""
    workflow_stage_status: StageStatus = StageStatus.PENDING
    child_count: int = 0
    #: The orchestrator split it into parts (`ticket_split_view`); its children are those parts.
    was_split: bool = False
    #: What it waits for, derived (`services.blocked_on`); None when it is not stuck.
    blocked_on: BlockedOn | None = None
    #: Who starts the re-run, when `blocked_on` is AGENT (`services.agent_retry`).
    agent_retry: AgentRetry | None = None
    #: Its unfinished prerequisites — the waits the tree cannot draw.
    waiting_on: list[WaitingOnRef] = []
    children: list["TicketTreeNode"] = []
    #: A copy of a ticket listed under an initiative that tracks it as a member
    #: (`initiative_members`). The ticket also sits under its real parent; the
    #: copy is a leaf, and `home_parent_external_id` names that parent.
    member_link: bool = False
    home_parent_external_id: str = ""


class FindingOccurrenceView(SQLModel):
    """One more sighting of this ticket's defect (`services.finding_occurrences`)."""

    evidence: str
    #: The ticket the run that saw it was working on; "" when an operator recorded it.
    seen_on: str = ""
    recorded_by: str
    recorded_at: datetime


class TicketDependencyRef(SQLModel):
    """A ticket at one end of an edge (dependency or relation), enough for the UI
    to render it."""

    id: str
    external_id: str
    title: str
    state: TicketState
    work_item_type: WorkItemType
    is_integration_review: bool = False
    workspace_slug: str = ""
    #: On a prerequisite: why it still holds this ticket — "not_done", or
    #: "not_landed" when it is done but its work is not on this ticket's target.
    #: None when it is met. Read from git, so only the detail view carries it.
    unmet_reason: str | None = None
    #: The branch a not-landed prerequisite has to land on.
    landing_target: str = ""
    #: Unmet, but a person started this ticket past it, so it no longer holds it.
    overridden: bool = False


class TicketSplit(SQLModel):
    """The orchestrator split this ticket into parts, before its own stages could run on."""

    stage_key: str
    split_at: datetime
    #: Each limit the ticket is over, as a phrase ("23,749-character description,
    #: over the 15,000 limit"). Empty when it has since been edited under both.
    over_limits: list[str] = Field(default_factory=list)


class DeliveryView(SQLModel):
    """Where a ticket's landed work stands against the base (`services.base_delivery`)."""

    state: Delivery
    #: Where it landed: its tree's integration branch, or its own branch.
    branch: str = ""
    #: The base commit holding it; set only when ``state`` is ON_BASE.
    on_base_sha: str = ""
    #: The base branch it is judged against ("main").
    base: str = ""
    #: The tree root whose publish carries it, when not on the base yet.
    root_id: str = ""
    root_ref: str = ""
    #: The root's pending "Publish failed" card, and what it says, when there is one.
    publish_card_id: str = ""
    publish_failure: str = ""
    #: What loregarden is doing about a failed landing it has not carded, and the
    #: failure itself; "" when no repair or retry is owed (`services.landing_holds`).
    landing_repair: str = ""


class TicketDetail(TicketSummary):
    #: Set only on the responses that start work. When the slot pool is full the
    #: request is queued rather than started, and the caller has to be able to
    #: tell those apart — the ticket looks the same either way.
    admission: dict | None = None
    description: str
    acceptance_criteria: list[str]
    #: Each criterion's stable id, in the same order: an editor sends them back
    #: beside the criteria so a reworded one keeps its id.
    acceptance_criterion_ids: list[str] = Field(default_factory=list)
    #: The subset of `acceptance_criteria` an operator has checked off.
    checked_acceptance_criteria: list[str]
    #: What the spec ruled out of scope, each with its reason.
    out_of_scope: list[str] = Field(default_factory=list)
    #: Trips through this piece's workflow, and its subtree's (`cycle_payload`).
    cycles: PieceCyclesView | None = None
    #: Why the ticket's branch changes nothing by design; "" when it should change something.
    no_diff_reason: str = ""
    #: Work model fields (design 2.1); see `services.piece_model`.
    kind: WorkKind = WorkKind.BUILD
    is_conceptual: bool = False
    estimate_low_cycles: int | None = None
    estimate_high_cycles: int | None = None
    risk_cause: str = ""
    risk_effect: str = ""
    risk_impact: str = ""
    is_integration_point: bool = False
    is_theme: bool = False
    #: Initiatives only: how this structure is drawn (design §9). Null until the
    #: subtree holds its first piece, which is a third state and not a fourth
    #: archetype (`services.archetype_choice`).
    archetype: StructureArchetype | None = None
    #: Snapshotted when the conceptual flag was cleared; null while unresolved.
    baseline_estimate_cycles: int | None = None
    #: What showed the approach was tried or built; null while unset.
    validation_reference: ValidationReference | None = None
    #: Tickets this one waits for (its prerequisites) and tickets waiting on it.
    dependencies: list[TicketDependencyRef] = Field(default_factory=list)
    dependents: list[TicketDependencyRef] = Field(default_factory=list)
    #: Tickets linked for context only — symmetric, and never an ordering constraint.
    related: list[TicketDependencyRef] = Field(default_factory=list)
    revision: int
    last_updated_by: str
    next_status: str
    blocking_issues: str
    #: The block in full. `blocking_issues` holds only a pointer when the message
    #: was too long to keep inline; this resolves it to the error artifact's text.
    block_message: str = ""
    state_locked: bool = False
    workflow_template_slug: str = ""
    workflow_template_name: str = ""
    workflow_transitions: list[WorkflowTransitionView] = Field(default_factory=list)
    artifacts: dict[str, Any]
    orchestration_runtime: WorkspaceRuntimeSettings = Field(
        default_factory=WorkspaceRuntimeSettings
    )
    #: This ticket's own override ("" = inherit).
    compatibility_posture: str = ""
    #: What actually applies once inheritance is resolved, plus where it came from —
    #: an inherited value is meaningless to the operator without its origin.
    resolved_compatibility_posture: str = ""
    compatibility_posture_source: str = ""
    #: Set when the orchestrator split this ticket into parts; None otherwise,
    #: including for a ticket given sub-items by hand.
    split: TicketSplit | None = None
    #: The live orchestration, so a run with no agent working (landing) still reads as running.
    active_orchestration: "OrchestrationRunView | None" = None
    ships_with: str = ""  # Its tree's integration branch; "" when it lands on the base itself.
    #: Whether its landed work is on the base yet (`services.base_delivery`).
    delivery: DeliveryView = Field(default_factory=lambda: DeliveryView(state=Delivery.NOT_LANDED))
    #: Each time a run saw this defect again instead of filing it twice, oldest first.
    occurrences: list[FindingOccurrenceView] = Field(default_factory=list)


class WorkspaceSummary(SQLModel):
    id: str
    slug: str
    name: str
    ticket_count: int
    blocked_count: int
    workflow_template_slug: str = ""


class WorkspaceTemplateUpdate(SQLModel):
    workflow_template_slug: str


class ApprovalView(SQLModel):
    id: str
    title: str
    level: str
    workspace_slug: str
    stage_key: str
    stage_name: str
    impact: str
    checklist: list[str] = Field(default_factory=list)
    route_options: list[dict[str, str]] = Field(default_factory=list)
    ticket_id: str
    ticket_external_id: str
    kind: str = "workflow_gate"
    run_id: str = ""
    tool_name: str = ""
    tool_input_json: str = "{}"
    cli_adapter: str = ""
    human_required_actions: list[HumanRequiredExitAction] = Field(default_factory=list)
    allowed_actions: list[ApprovalResolutionAction] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_allowed_actions(self):
        if ApprovalResolutionAction.APPROVE in self.allowed_actions and any(
            action.resolution_mode == ExitActionResolutionMode.RECHECK
            for action in self.human_required_actions
        ):
            raise ValueError("approve is not allowed while an action requires recheck")
        return self


class EventView(SQLModel):
    id: str
    type: EventType
    ticket_id: str | None
    workspace_id: str | None
    payload: dict[str, Any]
    created_at: datetime


class StartRunRequest(SQLModel):
    stage_key: str | None = None
    manual: bool = False
    auto_approve: bool = False
    timeout_seconds: int | None = None
    #: The lane to run in. None means any — the pool picks. A debug run spends
    #: the same machine capacity as any other, so it waits its turn like one.
    slot_number: int | None = None
    #: Dispatch the stage even though it has reached its retry budget. The
    #: breaker exists to stop a stage redispatching itself, not to stop a human
    #: deliberately re-running one; the override is recorded.
    force: bool = False
    #: Start it although it waits on prerequisites that are not done and
    #: landed. Recorded on its history; an edge linked later holds it again.
    ignore_prerequisites: bool = False


class HandoffCheckinRequest(SQLModel):
    """Sent by a pasted terminal-handoff command when it starts. The pid is the
    pasting shell's, used for local liveness checks by the stale-run reaper."""

    pid: int


class StartOrchestrationRequest(SQLModel):
    driver: OrchestrationDriver | None = None
    #: Null uses the profile's limit; 0 is unlimited, as in the profile. Negative
    #: is refused: the loop only compares limits above zero, so -1 ran every stage.
    max_stages: int | None = Field(default=None, ge=0)
    stop_at_stage_key: str | None = None
    auto_approve: bool = False
    #: Let the orchestrator sign off the design/plan stages' gate itself. Off
    #: means a person sees that gate in the inbox; `auto_approve` still wins.
    approve_design_plans: bool = True
    #: Let the run spend one repair turn on a harness/work block instead of
    #: waiting for a person (750).
    auto_repair: bool = True
    #: Max seconds each agent run in this orchestration (and its child tickets)
    #: may take. None keeps each agent's configured default.
    timeout_seconds: int | None = None
    #: The lane to run in. None means any — the pool picks the quietest free
    #: one, and a full pool parks the request in the shortest queue.
    slot_number: int | None = None
    #: Start it although it waits on prerequisites that are not done and
    #: landed. Recorded on its history; an edge linked later holds it again.
    ignore_prerequisites: bool = False


class ExternalHarnessPromptRequest(SQLModel):
    """Which outside harness the copied ticket prompt is being written for."""

    harness: ExternalHarness


class ExternalHarnessPromptView(SQLModel):
    harness: ExternalHarness
    ticket_id: str
    external_id: str
    workspace_slug: str
    prompt: str


class ExternalStageRunView(SQLModel):
    """One runnable member of a stage checked out to an external harness.

    A sequential stage yields exactly one of these; a parallel stage yields one
    per member of ``parallel_agents``, each with its own run, agent, skill and
    prompt. Every member shares ``repo_path`` — the tree is resolved once,
    before any of them start, so concurrent members cannot end up in different
    checkouts.
    """

    agent_run_id: str = ""
    run_code: str = ""
    agent_id: str = ""
    skill_name: str = ""
    prompt: str = ""
    repo_path: str = ""
    #: The branch ``repo_path`` was brought up to before it was handed over, so a
    #: harness run's results are comparable against a supervised run's rather
    #: than against an unknown base.
    target_branch: str = ""
    #: Non-empty when the tree could not be brought up to ``target_branch`` (an
    #: operator's uncommitted work, usually) or could not be checked at all. The
    #: same sentence appears once in ``prompt``: an agent that reads only the
    #: prompt — which is most of them — has to learn its base is stale before it
    #: commits.
    tree_warning: str = ""
    started_at: datetime | None = None


class ExternalStageView(SQLModel):
    """A stage checked out to an external harness, with the prompts to run it.

    ``runs`` is empty for a stage that runs nothing — a human approval gate, the
    terminal stage that finalized the workflow, or a blocked workflow.
    ``message`` says which, so the harness stops instead of inventing work.
    """

    stage_key: str = ""
    stage_name: str = ""
    parallel: bool = False
    runs: list[ExternalStageRunView] = Field(default_factory=list)
    message: str = ""
    #: What this stage is, in words, with the next primitive named — see
    #: ``services.stages.stage_shape``.
    stage_shape: str = ""


class ExternalStageResultView(SQLModel):
    """What one external stage member cost, and where the workflow went next.

    A parallel stage settles one member per call: ``workflow_stage_status``
    stays RUNNING until the last outstanding member is handed back, and
    ``stage_finalized`` says whether this call was that last one.
    """

    agent_run_id: str
    stage_key: str
    status: RunStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_seconds: float = 0.0
    workflow_stage_key: str = ""
    workflow_stage_status: StageStatus
    ticket_state: TicketState
    blocking_issues: str = ""
    workflow_finished: bool = False
    stage_finalized: bool = True
    outstanding_members: int = 0


class RunUsage(SQLModel):
    """What one agent run consumed, and under what model and effort.

    Every field defaults to ``None``, which means *nobody measured it* — never
    zero. A CLI that printed no usage block, an adapter with no usage surface,
    and a harness that declined to report all leave the field unset, so a run
    of unknown cost can never be summed in as a free one. Only figures an
    executor actually read are stored.

    ``input_tokens`` counts tokens billed at the full input rate. Cache reads
    and cache writes are priced differently and are recorded on their own, so
    the three are disjoint and their sum is the run's whole input context. Each
    adapter's own dialect is normalized to that in ``agents.run_usage``.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    model: str | None = None
    effort: str | None = None

    def measured(self) -> bool:
        """Whether any token figure was reported at all."""
        return any(
            value is not None
            for value in (
                self.input_tokens,
                self.output_tokens,
                self.cache_read_tokens,
                self.cache_write_tokens,
            )
        )


class OrchestrationRunView(SQLModel):
    id: str
    run_code: str
    ticket_id: str
    driver: OrchestrationDriver
    profile_slug: str
    #: The outside harness that drove this run, when one did. Null means this
    #: control plane's own agents ran it — the comparison baseline.
    external_harness: ExternalHarness | None = None
    status: OrchestrationRunStatus
    current_stage_key: str
    error_message: str
    started_at: datetime | None = None
    finished_at: datetime | None = None


class OrchestrationProfileView(SQLModel):
    slug: str
    name: str
    driver: OrchestrationDriver
    workflow_template: str
    orchestrator_skill: str = ""
    #: Whether gates *can actually run* — on, and something runnable resolves.
    gates_enabled: bool = False
    #: The raw `gates.enabled` switch, which is what the editor's toggle edits.
    #: It differs from `gates_enabled` when gates are on but nothing would run.
    gates_configured: bool = False
    gates_commands: list[str] = Field(default_factory=list)
    gates_transition_script: str = ""
    #: The transition script that will actually run, relative to the workspace
    #: root — the configured one, else the default path — or "" when neither exists.
    gates_transition_script_resolved: str = ""
    gates_autofix_commands: list[str] = Field(default_factory=list)
    gates_autofix_agent_fallback: bool = True
    gates_autofix_max_agent_attempts: int = 3
    #: Every placeholder a gate command may use, mapped to a sample value, so
    #: the editor can offer, validate and preview them from one source.
    gates_placeholders: dict[str, str] = Field(default_factory=dict)
    #: The fallback profile's workspace-agnostic checks, offered as one-click adds.
    gates_suggested_commands: list[str] = Field(default_factory=list)
    max_stages_per_run: int = 0
    #: The profile file these settings live in, repo-relative; None when no file
    #: stores them yet (the built-in fallback). Gate Studio's "Stored in".
    source_path: str | None = None


class GatesConfigUpdate(SQLModel):
    enabled: bool = False
    commands: list[str] = Field(default_factory=list)
    transition_script: str = ""
    # None leaves the saved value alone, so a client that edits only the three
    # fields above cannot wipe a hand-configured self-repair policy.
    autofix_commands: list[str] | None = None
    autofix_agent_fallback: bool | None = None
    autofix_max_agent_attempts: int | None = Field(default=None, ge=0, le=10)
    # The host capacity gate commands hold (services/gates/gate_capacity.py); None
    # keeps the saved value.
    capacity_footprint: DockerFootprint | None = None


class GateTestRequest(SQLModel):
    """Draft gate commands to try against the workspace before saving them."""

    commands: list[str] = Field(default_factory=list)
    from_stage: str = "implement"
    to_stage: str = "verify"


class GateTestCommandResult(SQLModel):
    template: str
    command: str
    outcome: GateOutcome
    message: str = ""
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0


class GateTestReport(SQLModel):
    repo_root: str
    #: The commit of `repo_root` the commands ran on, in a throwaway copy; ""
    #: when no copy could be made and nothing ran.
    head: str = ""
    transition: str
    results: list[GateTestCommandResult] = Field(default_factory=list)


class GitAutomationView(SQLModel):
    """What a queue is allowed to do with a finished run's work."""

    worktree: bool = True
    commit: bool = False
    push: bool = False
    open_pr: bool = False
    auto_merge: bool = False
    auto_resolve_conflicts: bool = True
    max_conflict_resolve_attempts: int = 2
    base_branch: str = "main"


class GitBoundary(SQLModel):
    """The git state a run executed against: which checkout, on what branch, at
    which commit, over how dirty a tree.

    One value rather than four loose parameters because the interesting uses are
    comparisons — the tree a stage inherited against the tree its predecessor
    attested to — and a comparison of four positional strings is a bug waiting
    for its argument order to be swapped.

    Every field is optional. A repo that cannot be read yields an empty boundary
    rather than an exception: a git read must never be the reason a dispatch
    fails, and an unrecorded boundary is `unknown`, which is not the same claim
    as a mismatch.
    """

    #: The checkout actually used — a worktree path when the run has one, the
    #: workspace root otherwise. A branch and sha say nothing without it.
    repo_path: str = ""
    #: Empty on a detached HEAD, which is a state, not a failure.
    branch: str = ""
    head_sha: str = ""
    #: Paths already dirty when the run started, so a sweep of pre-existing
    #: edits stays attributable to the tree the run inherited.
    dirty_paths: list[str] = Field(default_factory=list)

    @property
    def is_recorded(self) -> bool:
        """Whether this boundary says anything. An empty one is unknown."""
        return bool(self.repo_path and self.head_sha)


class DoctorFinding(SQLModel):
    """One environment check's result.

    Carries its own remediation because the person reading it is usually not the
    person who learned the fix — that knowledge currently lives in CLAUDE.md, in
    agent memory files, and in whoever hit the trap last.
    """

    check: DoctorCheck
    status: DoctorStatus = DoctorStatus.PASS
    #: One line on what was observed.
    finding: str = ""
    #: What to do about it. Empty on a PASS, where there is nothing to do.
    remediation: str = ""

    @property
    def ok(self) -> bool:
        return self.status is not DoctorStatus.FAIL


class AdvanceStageRequest(SQLModel):
    # backend decides transition; optional hint only for logging
    reason: str = ""


class RouteWorkflowRequest(SQLModel):
    from_stage_key: str
    outcome: str = "reject"
    next_stage_key: str = ""
    next_agent: str = ""
    blocking_issues: str = ""


class UpdateTicketRequest(SQLModel):
    # Rejects unknown fields rather than ignoring them. Pydantic's default of
    # dropping extras let PATCH answer 200 to a write it had silently discarded,
    # which cost a debugging session and taught an agent to stash acceptance
    # criteria in the description instead. A field this model lacks should fail
    # loudly at the edge.
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    description: str | None = None
    #: Replaces the stored list; omit to leave it alone, [] to clear it.
    acceptance_criteria: list[str] | None = None
    #: The id each of `acceptance_criteria` was read with, in the same order
    #: (None for a new one), so a reworded criterion keeps its identity and its
    #: earlier proof reads as stale rather than vanishing. Only with
    #: `acceptance_criteria`, aligned to the list as normalized.
    acceptance_criterion_ids: list[str | None] | None = None
    #: Replaces which criteria are checked off; omit to leave them alone. Any
    #: text the ticket's criteria do not contain is dropped.
    checked_acceptance_criteria: list[str] | None = None
    #: Replaces what the spec ruled out of scope; omit to leave it, [] to clear it.
    out_of_scope: list[str] | None = None
    #: Why the ticket's branch changes nothing by design; omit to leave it, "" to clear it.
    no_diff_reason: str | None = None
    #: Replaces the stored tags; omit to leave them alone, [] to clear them.
    tags: list[str] | None = None
    state: TicketState | None = None
    #: What the ticket waits for; required with ``state=parked``, and alone on a
    #: ticket already parked it replaces the open wait (`ticket_waits`).
    wait: ParkWait | None = None
    #: Move this work item under a different parent. Omit to leave it alone;
    #: "" detaches it (only legal for a milestone). `None` cannot mean "detach"
    #: here because this model uses None for "not supplied" throughout.
    parent_ticket_id: str | None = None
    priority: int | None = None
    branch: str | None = None
    workflow_stage_key: str | None = None
    workflow_stage_status: StageStatus | None = None
    workflow_template_slug: str | None = None
    stage_key: str | None = None
    stage_status: StageStatus | None = None
    stage_updates: dict[str, StageStatus] | None = None
    auto_state: bool | None = None
    #: "" clears the override so the ticket inherits again.
    compatibility_posture: str | None = None
    #: Per-ticket git automation overrides, as {key: value} for the keys that
    #: differ from the workspace policy (see GitAutomationConfig). {} clears the
    #: override so the ticket inherits again — which is not the same as an
    #: override with every flag false.
    git_automation: dict[str, bool | int | str] | None = None
    #: Work model fields (see `services.piece_model`). `None` is "not supplied", except an
    #: estimate bound sent as `None`, which clears it; the edit is judged on the state it leaves.
    #: `is_conceptual` is deliberately absent: setting or clearing it is the recorded
    #: "resolved" moment, which earns a validation reference, a baseline and a domain event,
    #: so `services.conceptual_transitions.set_conceptual` is its only writer. The model
    #: forbids extras, so a patch naming it is refused rather than silently dropped.
    kind: WorkKind | None = None
    estimate_low_cycles: int | None = None
    estimate_high_cycles: int | None = None
    risk_cause: str | None = None
    risk_effect: str | None = None
    risk_impact: str | None = None
    is_integration_point: bool | None = None
    is_theme: bool | None = None


class ApprovalAction(SQLModel):
    action: ApprovalResolutionAction
    answers: dict[str, str | list[str]] | None = None
    response: str = ""
    always_allow: bool = False
    allow_for_ticket: bool = False
    allow_for_stage: bool = False
    # Workflow gates only: an explicit earlier stage to route the ticket back
    # to. On approve, sends a passing gate back for formalization (code +
    # tests). On reject, overrides the template's default reject route.
    route_to_stage_key: str = ""


class TriageMessageCreate(SQLModel):
    content: str
    auto_approve: bool = False
    #: The assistant message holding the question card this message answers.
    #: Refused when that card is not a question here or is already answered.
    answers_question: str | None = None
    #: While a turn is running, keep the message and start it when that turn
    #: ends instead of refusing it (`chat_queue`). A question card's answer
    #: sends this; the composer does not.
    queue_if_busy: bool = False


class BtwQuestionCreate(SQLModel):
    content: str


class StudioGateCheck(SQLModel):
    kind: str = "workflow_gate"  # workflow_gate | ac_review | human_approval
    title: str = ""
    impact: str = ""


class StudioHandoffCheck(SQLModel):
    kind: str = "mcp_complete"  # mcp_complete | blocking_clear | custom
    prompt: str = ""


class StudioAgentToolGrants(SQLModel):
    """What tools an agent may reach, beyond which of them run unattended.

    Distinct from the auto-approve policy in ``services.tool_policy``: that
    answers "may this run without asking", this answers "is this offered at
    all". A tool withheld here never reaches the permission bridge, so it
    produces no approval row and no telemetry — which is why the default is
    ``INHERIT`` and why ``analyze_tool_grants`` exists to say what a narrowing
    would cost.

    ``mcp_servers`` names registered servers; empty means every enabled one,
    which is the behaviour that predates this model.
    """

    posture: ToolPosture = ToolPosture.INHERIT
    allowed_tools: list[CliTool] = Field(default_factory=list)
    disallowed_tools: list[CliTool] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)


class ToolGrantWarning(SQLModel):
    """A configured grant that will not do what it looks like it does."""

    code: ToolGrantWarningCode
    message: str
    tools: list[str] = Field(default_factory=list)


class StudioAgentCreate(SQLModel):
    slug: str
    name: str
    description: str = ""
    role_body: str = ""
    default_model: str = ""
    timeout: int = 600
    default_skill: str = ""
    mcp_enabled: bool = True
    mcp_tools: list[str] = Field(default_factory=list)
    gate_checks: list[StudioGateCheck] = Field(default_factory=list)
    handoff_checks: list[StudioHandoffCheck] = Field(default_factory=list)
    tool_grants: StudioAgentToolGrants = Field(default_factory=StudioAgentToolGrants)


class StudioAgentUpdate(SQLModel):
    # Rejects unknown fields rather than ignoring them. Pydantic's default of
    # dropping extras is what let this PATCH answer 200 to a `slug` change it
    # had silently discarded, and to any other key nobody declared (`role_bdy`
    # is the realistic shape). `slug` is declared *as well as* forbidding
    # extras, on purpose: forbidding alone would 422 every save the Studio
    # editor makes, and declaring alone would leave the next typo silent.
    model_config = ConfigDict(extra="forbid")

    #: Accepted so an echoed id is a no-op, never written to the agent row. The
    #: slug is a by-string key with no foreign key and no single owner, so a
    #: rename either rewrites run history or orphans it; `update_agent` raises
    #: `AgentSlugImmutable` for a value that differs after `slugify`.
    slug: str | None = None
    name: str | None = None
    description: str | None = None
    role_body: str | None = None
    default_model: str | None = None
    timeout: int | None = None
    default_skill: str | None = None
    mcp_enabled: bool | None = None
    mcp_tools: list[str] | None = None
    gate_checks: list[StudioGateCheck] | None = None
    handoff_checks: list[StudioHandoffCheck] | None = None
    tool_grants: StudioAgentToolGrants | None = None
    change_note: str | None = None


class StudioAgentView(SQLModel):
    id: str
    slug: str
    name: str
    description: str
    role_body: str
    role_file: str = ""
    #: None on a saved version: only the live row has a file to differ from.
    role_file_state: RoleFileState | None
    default_model: str = ""
    timeout: int
    default_skill: str
    mcp_enabled: bool
    mcp_tools: list[str]
    gate_checks: list[StudioGateCheck]
    handoff_checks: list[StudioHandoffCheck]
    tool_grants: StudioAgentToolGrants
    # Required, not defaulted: an empty list must mean "checked, nothing wrong",
    # never "nobody computed this". A default here would let a view built by a
    # forgetful call site report a clean bill of health it never established.
    tool_grant_warnings: list[ToolGrantWarning]
    built_in: bool = False
    read_only: bool = False
    version: int = 1
    created_at: datetime
    updated_at: datetime


class RoleFileComparison(SQLModel):
    """The prompt an agent runs on and the text of its file, both as stored."""

    role_file: str
    state: RoleFileState
    live_text: str
    file_text: str


class SkillFileComparison(RoleFileComparison):
    #: How many of the file's characters a prompt would leave out.
    file_cut: int


class SkillPromptText(SQLModel):
    """A skill's text as a prompt carries it, split where the cap cuts it."""

    kept: str
    cut: str


class StudioAgentVersionView(SQLModel):
    version: int
    created_by: str = ""
    change_note: str = ""
    created_at: datetime
    #: False when startup or a migration wrote it.
    by_person: bool
    change: VersionChange
    #: `StudioAgent` columns that differ from the version before, the prompt aside.
    changed_settings: list[str]
    added_tools: list[str]
    #: These three are filled for one version, not in the list. `prompt` is None there
    #: only for a version saved without it.
    prompt: str | None = None
    prompt_before: str | None = None
    snapshot: StudioAgentView | None = None


class StudioSkillCreate(SQLModel):
    slug: str
    name: str | None = None
    description: str | None = None
    body: str = ""
    markdown: str | None = None
    required_capabilities: list[str] = Field(default_factory=list)
    pack_id: str | None = None
    pack_commit: str | None = None
    upstream_name: str | None = None
    created_by: str = "studio-ui"
    change_note: str = ""


class StudioSkillUpdate(SQLModel):
    name: str | None = None
    description: str | None = None
    body: str | None = None
    markdown: str | None = None
    required_capabilities: list[str] | None = None
    pack_id: str | None = None
    pack_commit: str | None = None
    upstream_name: str | None = None
    created_by: str = "studio-ui"
    change_note: str


class StudioSkillView(SQLModel):
    id: str
    slug: str
    name: str
    description: str
    body: str
    required_capabilities: list[str]
    pack_id: str | None = None
    pack_commit: str | None = None
    upstream_name: str | None = None
    #: Relative to `agent_context/`; empty for a skill with no file. None of these four
    #: is set on a saved version's snapshot.
    role_file: str = ""
    role_file_state: RoleFileState | None = None
    #: Characters once placeholders are filled in, and how many of them a prompt carries.
    prompt_length: int | None = None
    prompt_cap: int | None = None
    built_in: bool = False
    read_only: bool = False
    version: int = 1
    created_at: datetime
    updated_at: datetime


class StudioSkillVersionView(SQLModel):
    """As `StudioAgentVersionView`; a skill has no tools to add."""

    version: int
    created_by: str = ""
    change_note: str = ""
    created_at: datetime
    by_person: bool
    change: VersionChange
    changed_settings: list[str]
    prompt: str | None = None
    prompt_before: str | None = None
    snapshot: StudioSkillView | None = None


class StudioSkillRestore(SQLModel):
    created_by: str = "studio-ui"
    change_note: str


class StudioMcpToolGuide(SQLModel):
    name: str
    description: str
    when_to_use: str
    example: str
    orchestrator_only: bool = False
    stage_agent: bool = True


class StudioAgentPreviewProfile(SQLModel):
    description: str = ""
    model: str = ""
    default_skill: str = ""
    timeout: int = 0
    always_apply: bool | None = None


class StudioAgentPreview(SQLModel):
    name: str = ""
    markdown: str
    sections: list[str]
    profile: StudioAgentPreviewProfile = Field(default_factory=StudioAgentPreviewProfile)


class StudioAgentPreviewRequest(SQLModel):
    slug: str = ""
    name: str = "Preview Agent"
    description: str = ""
    role_body: str = ""
    timeout: int = 600
    default_skill: str = ""
    mcp_enabled: bool = True
    mcp_tools: list[str] = Field(default_factory=list)
    gate_checks: list[StudioGateCheck] = Field(default_factory=list)
    handoff_checks: list[StudioHandoffCheck] = Field(default_factory=list)


class StudioWorkflowStage(ExitActionsStage):
    key: str
    name: str
    stage_type: str = "agent"
    agent_id: str = ""
    skill_name: str = ""
    optional: bool = False
    order: int = 0
    terminal: bool = False
    skip_when: str = ""
    classify_routes: list[ClassifyRoute] = Field(default_factory=list)
    parallel_agents: list[ParallelAgentSpec] = Field(default_factory=list)
    gate_commands: list[str] = Field(default_factory=list)
    model: str = ""
    # Carried so a publish round-trips them. A field WorkflowStageDef has and this
    # model does not is silently dropped the first time a template is published
    # from Studio — which is how `terminal` and `skip_when` were once lost, and
    # how a live template's evidence gates would be.
    required_evidence: list[str] = Field(default_factory=list)
    #: See `WorkflowStageDef.required_inputs`.
    required_inputs: list[StageInput] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    stage_brief: str = ""
    #: See `WorkflowStageDef.timeout_seconds`.
    timeout_seconds: int = 0
    #: See `WorkflowStageDef.alternative_group`.
    alternative_group: str = ""
    #: See `WorkflowStageDef.agent_group`.
    agent_group: str = ""
    #: See `WorkflowStageDef.agent_is_default`.
    agent_is_default: bool = False
    #: See `WorkflowStageDef.docker_footprint`. Here for the reason the comment
    #: above says: a field this model lacks is dropped the first time a template
    #: is published from Studio, and a stage that silently stops booking docker
    #: capacity would over-subscribe the daemon without anything reporting it.
    docker_footprint: DockerFootprint = DockerFootprint.NONE
    docker_cpus: float = 0.0
    docker_memory_mb: int = 0
    #: See `WorkflowStageDef.review_surface`: `WEB_PAGE`, `RENDERED_ASSET` or
    #: `TERMINAL`. Dropping it on publish would send a rendered-asset or terminal
    #: review back to demanding a browser instance.
    review_surface: VisualReviewSurface = VisualReviewSurface.WEB_PAGE


class StudioWorkflowCreate(SQLModel):
    slug: str
    name: str
    description: str = ""
    stages: list[StudioWorkflowStage] = Field(default_factory=list)
    transitions: list[dict[str, str]] = Field(default_factory=list)
    #: See `StudioWorkflowView.gate_commands`.
    gate_commands: list[str] = Field(default_factory=list)


class StudioWorkflowUpdate(SQLModel):
    name: str | None = None
    description: str | None = None
    stages: list[StudioWorkflowStage] | None = None
    transitions: list[dict[str, str]] | None = None
    #: Replaces the workflow's list when given; None leaves it as it is.
    gate_commands: list[str] | None = None
    change_note: str | None = None


class StudioWorkflowView(SQLModel):
    id: str
    slug: str
    name: str
    description: str
    stages: list[StudioWorkflowStage]
    transitions: list[dict[str, str]]
    #: Commands run on every handoff of this workflow, after the workspace's own
    #: and before the stage's (`gate_runner.collect_gate_commands`).
    gate_commands: list[str]
    published_template_id: str | None = None
    published_template_slug: str = ""
    built_in: bool = False
    source_path: str = ""
    read_only: bool = False
    version: int = 1
    created_at: datetime
    updated_at: datetime


class StudioWorkflowVersionView(SQLModel):
    version: int
    created_by: str = ""
    change_note: str = ""
    created_at: datetime
    snapshot: StudioWorkflowView | None = None


class StudioGenerateRequest(SQLModel):
    description: str


class StudioGeneratedAgent(SQLModel):
    name: str
    slug: str = ""
    description: str = ""
    role_body: str = ""
    default_skill: str = ""
    mcp_tools: list[str] = Field(default_factory=list)


class StudioGeneratedWorkflow(SQLModel):
    name: str
    slug: str = ""
    description: str = ""
    stages: list[StudioWorkflowStage] = Field(default_factory=list)


class RunMessageCreate(SQLModel):
    content: str


class RunLogLineView(SQLModel):
    """One rendered log line, as `run_log_stream` writes it into the log artifact."""

    time: str = ""
    tag: str = ""
    text: str = ""


class RunLogArtifact(SQLModel):
    """The stored `{lines, live}` log artifact, as `services.log_storage` writes it.

    Parsed rather than probed: the body comes back from the artifact store as plain JSON, and a
    hand-rolled `isinstance` check at the boundary is the schema check this model is.
    """

    lines: list[RunLogLineView] = Field(default_factory=list)
    #: The partial line being streamed right now; absent once the turn has ended.
    live: str | None = None


class RunLogView(SQLModel):
    """One run's rendered log — GET /api/runs/{id}/log, for the run-log modal.

    Mirrored on the client as `RunLog` in `client/src/api/runLogTypes.ts`.
    """

    id: str
    run_code: str
    agent_id: str
    skill_name: str
    stage_key: str
    status: str
    command: str
    #: The CLI that ran the turn, resolved from `command` by
    #: `services.cli_settings.adapter_for_command`. "" when the command is empty or names no
    #: adapter, which the Hive map renders as `activity unknown — adapter not recorded` rather
    #: than as an idle run (lg-hive-office-2784, S7). Never null: a missing key and `false` are
    #: different answers on the client and both branches are reachable.
    adapter: str = ""
    #: Whether this adapter is one that writes `call ·` lines
    #: (`services.tool_call_line.CALL_LINE_ADAPTERS`). A prediction about the log, not a reading
    #: of it — observed call lines outrank it, so a run with lines reads as active either way.
    call_lines_expected: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    #: Empty for runs that predate the log streamer, rather than a 404.
    lines: list[RunLogLineView] = Field(default_factory=list)
    live: str | None = None
    stderr: str = ""
    #: `tmux` or `file`, or "" for a row that records neither.
    transport: str = ""
    #: The `tmux attach` command for a live tmux run, composed server-side; "" when there is
    #: nothing to attach to.
    attach_command: str = ""


class McpServerCreate(SQLModel):
    name: str
    description: str = ""
    transport: str = "http"
    url: str = ""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    #: Name of an environment variable holding the credential — never the value.
    auth_env_var: str = ""
    enabled: bool = True
    #: "prompt" or "auto" — see services.tool_policy.
    tool_policy: str = "prompt"
    #: Calls per minute before further calls are refused. 0 means no ceiling.
    rate_limit_per_min: int = 0


class McpServerUpdate(SQLModel):
    name: str | None = None
    description: str | None = None
    transport: str | None = None
    url: str | None = None
    command: str | None = None
    args: list[str] | None = None
    auth_env_var: str | None = None
    enabled: bool | None = None
    tool_policy: str | None = None
    rate_limit_per_min: int | None = None


class McpServerView(SQLModel):
    id: str
    name: str
    description: str
    transport: str
    url: str
    command: str
    args: list[str]
    auth_env_var: str
    enabled: bool
    #: Whether that environment variable is actually set in this process. Lets
    #: the UI show "credential missing" without ever reading the value.
    auth_present: bool = False
    tool_policy: str = "prompt"
    #: 0 means no ceiling.
    rate_limit_per_min: int = 0
    #: Empty means never checked — distinct from checked-and-failing, and the
    #: UI says so rather than showing a server as healthy by default.
    last_checked_at: str = ""
    #: The cause, as a closed value. Every arm of the health badge is chosen
    #: from this field alone: no arm may be selected by matching on
    #: `last_health_error` prose.
    last_health_outcome: McpHealthOutcome = McpHealthOutcome.NOT_RECORDED
    last_health_ok: bool = False
    last_health_latency_ms: int = 0
    last_health_error: str = ""
    #: Tools the server reported when it was last checked.
    tools: list[str] = Field(default_factory=list)
    #: Empty means the tools were never listed — distinct from a server that
    #: answered `tools/list` with nothing.
    tools_listed_at: str = ""
    created_at: datetime
    updated_at: datetime


TicketTreeNode.model_rebuild()
TicketDetail.model_rebuild()
