"""SQLModel table definitions (the persisted schema)."""

import logging
from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.chat_enums import BaxterChatScope, ChatThreadMode
from loregarden.models.domain.enums import (
    DEFAULT_COMPATIBILITY_POSTURE,
    ApprovalKind,
    ApprovalStatus,
    BoundaryVerdict,
    BtwStatus,
    EventType,
    ExternalHarness,
    MemoryBriefingAssembly,
    MemoryBriefingOutcome,
    MonitorMode,
    OrchestrationDriver,
    OrchestrationRunStatus,
    ReferencePageKind,
    RunStatus,
    RunUsageStatus,
    SidebarEntryKind,
    StageFanoutAttemptStatus,
    StageFanoutGroupStatus,
    StageFanoutOutcome,
    StageStatus,
    StageVerdictChannel,
    StructureArchetype,
    TicketState,
    TicketStudioSessionStatus,
    ViewKind,
    str_enum_column,
    utcnow,
)
from loregarden.models.domain.outcome_enums import OutcomeRung, UndeterminedReason
from loregarden.models.domain.process_enums import AgentTransport
from loregarden.models.domain.provider_fallback_enums import ProviderUnavailableCause
from loregarden.models.domain.transcript_column import CompactTranscript
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.models.domain.work_kinds import WorkKind
from sqlalchemy import CheckConstraint, Column, Index, UniqueConstraint
from sqlalchemy.orm import deferred
from sqlmodel import Field, SQLModel

logger = logging.getLogger(__name__)


class Workspace(SQLModel, table=True):
    __tablename__ = "workspaces"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    # Leading segment of every ticket id in this workspace ("lor" → lor-mcp-gateway-142).
    # Derived from the slug at creation and editable afterwards; see services.tickets.ticket_ids.
    # Changing it re-spells future ids only — issued ids stay resolvable through
    # Ticket.ticket_number, which is what a shared id actually resolves on.
    ticket_prefix: str = Field(default="", index=True)
    # Highest ticket number ever issued here. Held on the workspace rather than
    # read off max(tickets.ticket_number) so deleting the newest ticket cannot
    # hand its number — and every link anyone shared to it — to the next one.
    last_ticket_number: int = Field(default=0)
    repo_path: str = ""
    workflow_template_id: str | None = Field(default=None, foreign_key="workflow_templates.id")
    workflow_override_json: str = "{}"
    orchestration_profile_slug: str = ""
    cli_adapter: str = ""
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
    permission_allowlist_json: str = "[]"
    #: The ordered providers a stage run moves to when its own is unavailable:
    #: a JSON list of `FallbackChainEntry`. "[]" keeps one provider, then park
    #: or block. See `services.provider_fallback`.
    cli_fallback_chain_json: str = "[]"
    #: The commands that provision a fresh worktree of this repository: a JSON
    #: list of `WorktreeSetupStep`. "[]" provisions from the lockfiles the tree
    #: tracks. See `services.worktree_environment`.
    worktree_setup_json: str = "[]"
    # Workspace-wide default; a ticket or any of its ancestors may override it.
    compatibility_posture: str = DEFAULT_COMPATIBILITY_POSTURE.value
    created_at: datetime = Field(default_factory=utcnow)
    # Set when the operator archives the workspace from the Workspaces page, which
    # lists it apart from the active ones. Display only: its tickets, runs and
    # instances are untouched, and restoring clears it.
    archived_at: datetime | None = None


class WorkflowTemplate(SQLModel, table=True):
    __tablename__ = "workflow_templates"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    # JSON list of stage definitions
    stages_json: str = "[]"
    transitions_json: str = "[]"
    # JSON list of commands run on every handoff of this workflow, after the
    # workspace's own and before the stage's (`gate_runner.collect_gate_commands`).
    # `server_default` because migrations seed templates by raw INSERTs that
    # predate the column and do not name it.
    gate_commands_json: str = Field(default="[]", sa_column_kwargs={"server_default": "[]"})
    source_path: str = ""
    # Current head version; every edit/publish bumps this and appends a
    # WorkflowTemplateVersion snapshot.
    version: int = Field(default=1)
    # True for seeded (YAML-origin) templates; a provenance badge, not an edit gate.
    built_in: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)


class WorkflowTemplateVersion(SQLModel, table=True):
    """Append-only snapshot of a workflow template at each edit/publish. History
    is never mutated; a restore appends a new version equal to an old snapshot."""

    __tablename__ = "workflow_template_versions"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    template_id: str = Field(foreign_key="workflow_templates.id", index=True)
    version: int
    snapshot_json: str = "{}"
    created_by: str = ""  # seed | studio-ui | api
    change_note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Ticket(SQLModel, table=True):
    __tablename__ = "tickets"
    __table_args__ = (
        # workspace_id is NULL iff work_item_type is initiative (lg-initiatives-cross-732).
        CheckConstraint(
            "(workspace_id IS NULL) = (work_item_type = 'initiative')",
            name="ck_tickets_workspace_binding",
        ),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    # The shareable id: "<workspace prefix>-<milestone code>-<ticket_number>", e.g.
    # lor-mcp-gateway-142. Spelled by services.tickets.ticket_ids from the three columns
    # below; unique per workspace and, because the prefix is, unique overall.
    external_id: str = Field(index=True)
    # The authoritative half of external_id. Monotonic per workspace, assigned once,
    # never reused. The milestone segment is decorative: re-parenting a ticket
    # re-spells external_id, and lor-anything-142 still resolves to ticket 142, so a
    # link shared before the move keeps working.
    ticket_number: int = Field(default=0, index=True)
    # Set on milestone tickets only — the segment their whole subtree carries. Blank
    # on every other work item, which inherits its nearest milestone ancestor's code.
    milestone_code: str = Field(default="")
    # The pre-restructure external_id (e.g. "456-one-dispatch-decision-instead-of").
    # Kept because it is written into git branches, PR titles, handoff artifacts, and
    # the learning vault, none of which this rename can reach; resolution accepts it
    # forever. Blank for tickets created after the restructure.
    legacy_external_id: str = Field(default="", index=True)
    # Null only for initiatives — CHECK ck_tickets_workspace_binding enforces the pair.
    workspace_id: str | None = Field(default=None, foreign_key="workspaces.id", index=True)
    title: str
    description: str = ""
    state: TicketState = Field(
        default=TicketState.BACKLOG,
        sa_column=str_enum_column(TicketState, TicketState.BACKLOG),
    )
    priority: int = Field(default=3, ge=1, le=3)
    branch: str = ""
    # Where this ticket's work landed: the first commit on `landed_branch`
    # that contains it — the merge commit when a merge brought the branch in,
    # the branch tip when `landed_branch` fast-forwarded to it. Written by
    # `land_ticket` at the terminal stage. Empty means not landed — which is
    # not "done": a dependent's readiness reads this.
    landed_sha: str = ""
    landed_branch: str = ""
    # A commit on the base that holds this ticket's landed work, recorded by
    # `base_delivery.record_base_holdings` the first time the base is seen
    # holding it. Empty while it is not on the base, or before anything looked:
    # `landed_sha` set and this empty is "landed, not on main".
    on_base_sha: str = ""
    # The absolute path of the file a ticket was imported from
    # (`ticket_import_service`), written through `create_ticket(on_insert=…)`.
    # Empty for every ticket no import created, by design and not back-filled:
    # nothing read this column before it existed, so there is no source path
    # left to recover for an earlier import. Nothing parses it.
    source_ref: str = ""
    milestone: str = ""
    work_item_type: WorkItemType = Field(
        default=WorkItemType.TASK,
        sa_column=str_enum_column(WorkItemType, WorkItemType.TASK, index=True),
    )
    parent_ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    # Work model (design 2.1): what the work is for, independent of depth.
    kind: WorkKind = Field(
        default=WorkKind.BUILD, sa_column=str_enum_column(WorkKind, WorkKind.BUILD, index=True)
    )
    # An unknown region: estimate range + risk record, no runnable work yet.
    is_conceptual: bool = Field(default=False)
    # Cycles, integer; both set or both null (services.piece_model).
    estimate_low_cycles: int | None = None
    estimate_high_cycles: int | None = None
    #: The point estimate snapshotted when the conceptual flag was cleared, which
    #: actual cycles are compared against. Null until the piece is resolved; the
    #: range bounds above stay, so the original uncertainty remains auditable.
    baseline_estimate_cycles: int | None = None
    #: What showed the approach was tried or built, not only reasoned: a
    #: `ValidationReference` as JSON (`models.domain.start_hold`). Blank means
    #: unset; any shape other than the two discriminated ones is refused on clear.
    validation_reference_json: str = ""
    risk_cause: str = ""
    risk_effect: str = ""
    risk_impact: str = ""
    # Descendants' work lands on this ticket's branch; its subtree sits in one workspace.
    is_integration_point: bool = Field(default=False)
    # A standing Inventory area: never completes, holds no blueprint.
    is_theme: bool = Field(default=False)
    #: How this initiative's structure is drawn (design §9) — chosen by
    #: `services.construction_archetype`'s classifier over the dependency shape
    #: and frozen once written, so it does not flip as pieces are added. NULL is
    #: the third state ("not chosen yet"), which is why there is no fourth enum
    #: member: `services.archetype_choice.choose_archetype` defers the write
    #: until the parent subtree holds at least one piece. `block_kind` above is
    #: the same "an enum value, or not yet" shape.
    archetype: StructureArchetype | None = Field(
        default=None, sa_column=str_enum_column(StructureArchetype, nullable=True)
    )
    acceptance_criteria_json: str = "[]"
    #: Each criterion's stable id, in the same order as `acceptance_criteria_json`.
    #: Written only by `db.criterion_id_guard` at flush: an unchanged criterion
    #: keeps its id across any edit, so a settlement keyed by it finds it.
    criterion_ids_json: str = "[]"
    #: The criteria an operator has ticked off, by text (services.acceptance_criteria).
    checked_criteria_json: str = "[]"
    #: What the spec ruled out of this ticket's scope, each entry with its reason;
    #: same shape as the criteria. Reviewers check findings against it (scope_round).
    out_of_scope_json: str = "[]"
    #: Why this ticket's own branch changes nothing by design: its deliverable is
    #: control-plane state in this repository (an artifact revision, a ticket
    #: edit, a workflow-template change), or it lands in another repository.
    #: Non-empty, the stages that declare the diff as an input run without one
    #: (`stage_readiness`); empty, an empty branch at such a stage blocks it.
    no_diff_reason: str = ""
    #: Free-form labels, a JSON array of strings (see services.tickets.ticket_tags for the
    #: one place they are normalized). Not a table: tags carry no attributes of
    #: their own and are only ever read alongside the ticket that owns them.
    tags_json: str = "[]"
    workflow_stage_key: str = ""
    workflow_stage_status: StageStatus = Field(
        default=StageStatus.PENDING,
        sa_column=str_enum_column(StageStatus, StageStatus.PENDING),
    )
    revision: int = Field(default=0)
    last_updated_by: str = ""
    next_agent: str = ""
    next_status: str = "Proceed"
    blocking_issues: str = ""
    #: Who can unblock this, when `blocking_issues` is set — see
    #: `models.domain.block_kinds`. Null while nothing is blocked, and for a
    #: block the classifier has not yet seen (the reconciler sweeps those).
    block_kind: BlockKind | None = Field(
        default=None, sa_column=str_enum_column(BlockKind, nullable=True)
    )
    # Authoritative "run this agent next for the current stage" pin, set only when
    # a scoped implementer is denied a write onto a sibling implementer's subtree
    # (see agent_scope / permission_bridge). Outranks classify keyword-scoring in
    # resolve_stage_execution and is cleared the moment it is consumed at dispatch,
    # so it steers exactly one re-run and cannot become a sticky stale hint.
    scope_reroute_agent: str = ""
    # One-shot waiver armed when a person approves a parked stage (see
    # services.stages.stage_parking): the stage the waiver covers, and the approval that
    # granted it. Both cleared the moment the matching stage dispatches, so a
    # human's "run it anyway" waives the pre-dispatch checks for exactly that one
    # run — without it the re-dispatched stage trips the same check and parks
    # again, forever. Stage-scoped so waiving `implement` cannot waive `verify`.
    dispatch_waiver_stage_key: str = ""
    dispatch_waiver_approval_id: str = ""
    # A synthesized "review that the parent's children integrate" work item. It is
    # childless (so it runs its own workflow, unlike an aggregator parent) and is
    # ordered to run last among its siblings (see child_sort_key). Added under
    # feature/milestone parents by the Ticket Studio draft repair and the backfill.
    is_integration_review: bool = Field(default=False)
    state_locked: bool = Field(default=False)
    workflow_disabled: bool = Field(default=False)
    #: When a person deferred this blocked ticket so its dependents proceed
    #: without it (`ticket_deferral`), and why. A deferral lasts until the
    #: ticket is resolved or undeferred; the autopilot's sweeps retry it.
    deferred_at: datetime | None = None
    deferred_reason: str = ""
    # Per-ticket override of the workspace's git automation policy, as a JSON
    # object holding only the keys that differ (see GitAutomationConfig). Empty
    # means "inherit the profile" — which is not the same as "everything off",
    # so this cannot be a set of boolean columns defaulting to false.
    git_automation_json: str = ""
    triage_runtime_json: str = "{}"
    orchestration_runtime_json: str = "{}"
    permission_allowlist_json: str = "[]"
    # Blank = inherit from the nearest ancestor that sets one, else the workspace.
    # Milestones are tickets, so this one column covers milestone- and ticket-level.
    compatibility_posture: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: When the ticket last entered `done`/`wont_do`; null while open. Stamped by
    #: `ticket_state_service._write`, the one place state is written, because
    #: `TicketStateChanged` misses every stage-derived close — schedule
    #: forecasts read their throughput from this.
    resolved_at: datetime | None = Field(default=None, index=True)


class WorkflowInstance(SQLModel, table=True):
    __tablename__ = "workflow_instances"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    template_id: str = Field(foreign_key="workflow_templates.id")
    # Template version this ticket is pinned to. Stage definitions resolve from
    # this version's snapshot, so editing the template does not mutate an
    # in-flight ticket. Null on rows that predate versioning (fall back to head).
    template_version: int | None = Field(default=None)
    current_stage_key: str = ""
    stages_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class OrchestrationRun(SQLModel, table=True):
    __tablename__ = "orchestration_runs"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_code: str = Field(index=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    driver: OrchestrationDriver = Field(
        default=OrchestrationDriver.BUILTIN_AUTOPILOT,
        sa_column=str_enum_column(
            OrchestrationDriver, OrchestrationDriver.BUILTIN_AUTOPILOT, index=True
        ),
    )
    profile_slug: str = ""
    #: Caller-supplied, so a retry after an ambiguous failure finds the run its
    #: first attempt may or may not have created. Empty means the caller did not
    #: ask for the guarantee, and many rows share that — hence a partial unique
    #: index rather than a plain one. Deliberately NOT derived from wall-clock
    #: time or arguments: two legitimate sequential starts of the same ticket are
    #: a real thing, and a derived key would silently collapse them into one
    #: (lg-workflow-integrity-696).
    idempotency_key: str = Field(default="", index=True)
    # Set when a harness outside this control plane drove the run from a pasted
    # prompt (see services/external_harness.py). Null means loregarden's own
    # agents ran it. Indexed because comparing harnesses is the point of the
    # column — it is always read as a filter, never on its own.
    #: Renewed by any control-plane write naming this run. The liveness signal
    #: `status` could never be — only the owner moves a status, so an owner that
    #: walked away left the run claiming to be alive forever. Null means never
    #: renewed, which reads as the run's own start time.
    last_seen_at: datetime | None = None
    external_harness: ExternalHarness | None = Field(
        default=None,
        sa_column=str_enum_column(ExternalHarness, index=True, nullable=True),
    )
    status: OrchestrationRunStatus = Field(
        default=OrchestrationRunStatus.QUEUED,
        sa_column=str_enum_column(OrchestrationRunStatus, OrchestrationRunStatus.QUEUED),
    )
    current_stage_key: str = ""
    error_message: str = ""
    auto_approve: bool = Field(default=False)
    stop_at_stage_key: str = ""
    #: Whether this run may sign off the design/plan stages' gate itself
    #: (`services.design_plan_gate`). On by default; the run modal hands the
    #: gate to a person by turning it off. Threads like `auto_approve`.
    approve_design_plans: bool = Field(default=True)
    #: Whether a harness/work block gets its one repair turn under this run
    #: (`services.block_repair`, 750). Off restores "block and wait".
    auto_repair: bool = Field(default=True)
    # Per-orchestration override of the workspace profile's monitor mode, for
    # this run and every child ticket orchestration it recurses into. Null =
    # use the profile. Lives here, beside auto_approve and
    # timeout_override_seconds, because those are the other per-run autonomy
    # dials and they already thread through nested execute() calls.
    monitor_mode: MonitorMode | None = Field(
        default=None, sa_column=str_enum_column(MonitorMode, nullable=True)
    )
    # Per-orchestration agent timeout for every stage run this orchestration
    # (and its child ticket orchestrations) starts. Null = each agent's default.
    timeout_override_seconds: int | None = Field(default=None)
    # Cooperative stop: set by the API, observed by BuiltinOrchestrator between
    # stages. Null means no cancel has been requested.
    cancel_requested_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


#: `agent_runs.stdout` is a run's whole stream-json transcript, stored inline:
#: 3.5 GB over 4,855 rows on the live database (~740 KB a run, 2026-11-05).
#: Deferred at the mapper so a plain `select(AgentRun)` stops dragging it off
#: disk. A reader inside a session still gets it, one extra query per row; a
#: query that reads it over many rows asks for it with `undefer(AgentRun.stdout)`.
#: Declared through `__mapper_args__` because SQLModel ignores
#: `mapped_column(deferred=True)`. Two consequences for callers: reading it on a
#: detached run raises `DetachedInstanceError`, and `model_dump()` on a run whose
#: stdout was never loaded leaves the key out.
#: `stderr` is left eager: its writers cap it at 4,000 characters.
#: Compacted on write (`CompactTranscript`): by 2026-12-07 it had reached 6.8 GB.
_AGENT_RUN_STDOUT = Column("stdout", CompactTranscript, nullable=False, default="")


class AgentRun(SQLModel, table=True):
    __tablename__ = "agent_runs"
    __mapper_args__ = {"properties": {"stdout": deferred(_AGENT_RUN_STDOUT)}}

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_code: str = Field(index=True)
    # Null for workspace-scoped runs (Home Baxter chat), which answer about the
    # whole workspace rather than one work item.
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    orchestration_run_id: str | None = Field(
        default=None, foreign_key="orchestration_runs.id", index=True
    )
    agent_id: str
    # Version of the agent definition this run executed under (null pre-versioning).
    agent_version: int | None = Field(default=None)
    # The harness that executed this stage, when it was not this control plane's
    # own subprocess — inherited from the orchestration run that opened it.
    external_harness: ExternalHarness | None = Field(
        default=None,
        sa_column=str_enum_column(ExternalHarness, index=True, nullable=True),
    )
    skill_name: str = ""
    stage_key: str = ""
    #: Indexed because every reaper and the whole boot sweep select on it, and
    #: this table carries `stdout`/`stderr` inline: an unindexed
    #: `status IN (...)` is a full scan that drags every row's overflow pages
    #: off disk. At 1224 rows that was 277MB of I/O per pass, ~8 passes per
    #: boot, and the app serves nothing until they finish (0127).
    status: RunStatus = Field(
        default=RunStatus.QUEUED,
        sa_column=str_enum_column(RunStatus, RunStatus.QUEUED, index=True),
    )
    command: str = ""
    # Paths this run left dirty, so its commit can be scoped to its own work
    # instead of sweeping unrelated edits out of the workspace.
    #: What this run touched, as a JSON list. `[]` alone cannot say whether the
    #: recorder looked and found nothing or never ran — read
    #: `changed_paths_recorded_at` to tell those apart.
    changed_paths_json: str = "[]"
    #: When the recorder produced the value above. NULL means NO RECORD: the run
    #: never reached the recorder, or git could not be read.
    #:
    #: A companion column rather than making `changed_paths_json` nullable,
    #: which would need a full SQLite table rebuild of `agent_runs` — 40-odd
    #: columns with foreign keys pointing at it — to drop one NOT NULL. This is
    #: additive and answers the same question.
    #:
    #: The question matters because `[]` meant three things at once and 1086 rows
    #: hold it: looked-and-found-nothing, never-looked, and (before PR #254) the
    #: read failed. That is why lg-workflow-integrity-406 could not be measured
    #: twice running. Rows written before this stay ambiguous — their meaning is
    #: unknown and inventing one would be worse (lg-workflow-integrity-676).
    changed_paths_recorded_at: datetime | None = None
    #: What this run READ, as a JSON list of repo-relative paths. Recovered from
    #: the CLI transcript, which carries the tool calls in two schemas — see
    #: `agents/executors/read_paths`. Search scopes (Grep/Glob) are deliberately
    #: excluded; these are files whose contents the run opened.
    #:
    #: Reviewers write nothing, so `changed_paths_json` cannot tell two review
    #: runs apart. This is what lg-workflow-integrity-499 intersects a rework
    #: diff against to decide whether a lens that passed has anything to
    #: re-derive.
    read_paths_json: str = "[]"
    #: When the reader above ran. NULL means NO RECORD — the run predates this
    #: column, or never reached the recorder. `[]` with a stamp means the run
    #: read nothing inside the repo, which is a real answer and a different one
    #: (lg-workflow-integrity-681, following 675's companion-column pattern
    #: rather than repeating the ambiguity it had to unpick).
    #:
    #: A list at exactly `read_paths.MAX_READ_PATHS` may be truncated and should
    #: be read as incomplete rather than exhaustive.
    read_paths_recorded_at: datetime | None = None
    #: Searches of this run that covered most of the repository, as a JSON list
    #: of `tree_scan.TreeScan`: each one a breach of the document budget
    #: (`services/retrieval_budget`), with the files it covered as its cost.
    #: NULL in the stamp means nobody looked; `[]` with one means no such search.
    tree_scans_json: str = "[]"
    tree_scans_recorded_at: datetime | None = None
    #: Secret-free snapshot of what this run's runtime could do at dispatch —
    #: capability / credential / authority statuses only. Empty means no
    #: snapshot was captured (pre-exit-actions runs, or a path that never
    #: reached assign_dispatch_exit_actions).
    runtime_exit_action_snapshot_json: str = ""
    #: JSON list of exit-action keys this dispatch is expected to execute.
    assigned_exit_action_keys_json: str = "[]"
    #: JSON list of exit-action keys a passing stage report attested.
    #: Clearing a requirement never writes here — only attest_assigned_actions.
    completed_exit_action_keys_json: str = "[]"
    # The git boundary this run started from — see schemas.GitBoundary, which is
    # how these four are read and written. Recorded at dispatch, after the
    # execution root and branch are resolved, so it describes the tree the agent
    # actually saw. All empty means the boundary could not be read, which is
    # `unknown` rather than a mismatch.
    start_repo_path: str = ""
    start_branch: str = ""
    start_head_sha: str = ""
    start_dirty_paths_json: str = "[]"
    # How that boundary compared to the one the last handoff attested against.
    # Written for every dispatch, matching verdicts included, so the mismatch
    # rate is queryable — it is what decides when enforcement can move from
    # record-only to blocking.
    start_boundary_verdict: BoundaryVerdict = Field(
        default=BoundaryVerdict.UNKNOWN,
        sa_column=str_enum_column(BoundaryVerdict, BoundaryVerdict.UNKNOWN),
    )
    # Doctor checks that failed before this run was dispatched, as a JSON array
    # of check ids. Only the failures: an empty array is a healthy environment,
    # and storing seven "fine"s per dispatch to record the one case anyone
    # queries is not worth the rows.
    start_preflight_failures_json: str = "[]"
    # The approval that let this run start despite a failing pre-dispatch check,
    # or "" for the ordinary case. Non-empty means a person was asked and said
    # run it anyway — read at dispatch to skip parking, and kept afterwards so a
    # run that failed in a knowingly broken environment can be told apart from
    # one that failed on its own merits.
    dispatch_waiver_approval_id: str = ""
    stdout: str = Field(default="", sa_column=_AGENT_RUN_STDOUT)
    stderr: str = ""
    auto_approve: bool = Field(default=False)
    timeout_override_seconds: int | None = Field(default=None)
    # Terminal-handoff liveness. A handoff run is created RUNNING before any
    # process exists — the pasted command's check-in records when (and as which
    # shell pid) it actually started, so a handoff that was never pasted, or
    # whose terminal died, can be reaped instead of blocking the ticket forever.
    handoff_accepted_at: datetime | None = None
    handoff_pid: int | None = None
    #: The detached agent process, and a fingerprint that survives pid reuse.
    #: Separate from handoff_pid: that one names a terminal a human pasted into,
    #: this one names a process this server spawned. See services/process_identity.
    agent_pid: int | None = None
    agent_pid_identity: str = ""
    #: How that process was detached. NULL is the truthful value for every run
    #: that predates the column — 1,449 of them have no process identity either
    #: and never will — so the UI renders it as an em dash rather than guessing
    #: `file`. See models.domain.process_enums.AgentTransport.
    agent_transport: AgentTransport | None = Field(
        default=None,
        sa_column=str_enum_column(AgentTransport, nullable=True),
    )
    #: Why a failed run failed, in the block vocabulary: `HARNESS` when it never
    #: got to do the work (a CLI usage limit, auth, a spawn failure, loregarden's
    #: own crash), `WORK` when it did and the result was refused, `CONFLICT` when
    #: its checkout could not take its target. Written with the status by
    #: `services.runs.run_state.transition`, the only writer of a status; the
    #: integration merge turn's attempt budget counts only `WORK`
    #: (lg-milestone-that-959). Null on any other status.
    failure_kind: BlockKind | None = Field(
        default=None,
        sa_column=str_enum_column(BlockKind, nullable=True),
    )
    #: The four-rung grade the control plane *observed* for this run, or NULL.
    #: Written only by `services/observed_outcome.settle_observed_outcomes`,
    #: from recorded events, artifacts and ticket states — never from anything
    #: the run's agent reported about itself (lg-verdict-outcome-137, S4).
    observed_outcome: OutcomeRung | None = Field(
        default=None,
        sa_column=str_enum_column(OutcomeRung, nullable=True),
    )
    #: Why a graded run carries no rung. Exactly one of this and the column
    #: above is set on a graded run; both NULL with a stamp is a state the
    #: disposition type forbids.
    observed_undetermined: UndeterminedReason | None = Field(
        default=None,
        sa_column=str_enum_column(UndeterminedReason, nullable=True),
    )
    #: When the settle pass graded this run. NULL across all three columns means
    #: *nobody has graded it yet*, which is what candidate selection reads — a
    #: NULL rung alone cannot say that, because an Undetermined run has one too.
    #:
    #: Deliberately unindexed, with the other two: this table carries deferred
    #: `stdout` inline and is scanned by every reaper, so an index is paid on
    #: every write for a read nobody has measured yet (0127 measured 277MB of
    #: I/O per pass before `status` was indexed against a number). Measure first.
    observed_outcome_at: datetime | None = None
    #: Set on a run dispatched on a fallback-chain provider: the provider its
    #: stage moved off, the one it moved to, and why (`services.provider_fallback`).
    #: "" / None on a run that did not switch.
    fallback_from_adapter: str = ""
    fallback_to_adapter: str = ""
    fallback_cause: ProviderUnavailableCause | None = Field(
        default=None,
        sa_column=str_enum_column(ProviderUnavailableCause, nullable=True),
    )
    #: The CLI session this run's turn ran in, read from its `result` envelope
    #: (claude, cursor). "" when it reported none. A rework round may resume it.
    cli_session_id: str = ""
    #: Set on a rework round (`services/rework_resume`): the rework finding it
    #: answers, and either the run whose session it resumed or why it ran fresh.
    #: All three "" means the run was not a rework round. An ask (`asked_by_run_id`)
    #: also sets `resumed_from_run_id`, to the earlier run it asked.
    rework_feedback_id: str = ""
    resumed_from_run_id: str = ""
    resume_skip_reason: str = ""
    #: The agent group this run dispatched; "" for an ungrouped run (`agent_run_groups`).
    agent_group_key: str = ""
    #: JSON list of the step keys this run was given, in order; "[]" when ungrouped.
    covered_stage_keys_json: str = "[]"
    #: What this run told the stages after it (its report's `notes_for_next_stage`):
    #: files, symbols and gotchas they would otherwise rediscover (`stage_digest`).
    next_stage_notes: str = ""
    #: Set on an ask (`services/stages/stage_ask`): the stage run that asked the earlier
    #: stage whose session this run resumed (`resumed_from_run_id`). "" otherwise.
    asked_by_run_id: str = ""
    #: Set on an external-harness stage run a ticket chat checked out
    #: (`begin_external_stage` called from a Baxter turn): that turn's run id.
    #: The chat is the writer behind such a run, so it is not shut out of the
    #: worktree by it (`triage_service.resolve_ticket_chat_mode`). "" otherwise.
    checked_out_by_run_id: str = ""
    #: Lane and attempt this dispatch was keyed by, and when it was first executed (`dispatch_key`).
    dispatch_key: str = ""
    execution_claimed_at: datetime | None = None
    #: The spec this run was given, and its sha256; "" is no record (`spec_snapshot`).
    spec_snapshot_json: str = ""
    spec_hash: str = ""
    #: Renewed by the thread supervising this run; see services/runs/run_lease.
    #: Null means never renewed, which reads as the run's start time.
    last_seen_at: datetime | None = None
    # Cooperative stop: set by the API, observed by the permission bridge /
    # print-mode loop. Null means no cancel has been requested.
    cancel_requested_at: datetime | None = None
    # The isolated checkout this run executes in, when it has one. Null means
    # the run uses the shared workspace root. Orchestration set this attribute
    # before the column existed, so it silently did not persist and every
    # worktree created for a parallel run was orphaned.
    #
    # Indexed but deliberately not a foreign key: `worktrees.agent_run_id`
    # already points back here, and declaring both directions gives SQLAlchemy
    # a table cycle it cannot order ("unresolvable cycles between tables
    # agent_runs, worktrees"). The worktree side owns the constraint.
    worktree_id: str | None = Field(default=None, index=True)
    # What this run cost, and what it was charged against. See
    # `schemas.RunUsage`, which is how these six are read and written, and
    # `agents.run_usage` for each CLI's dialect.
    #
    # All nullable with no default on purpose: NULL means *nobody measured it*,
    # which is not zero. Every row written before 0095 has no usage data and
    # never will, a local adapter reports none, and a run killed mid-flight may
    # never print its usage block. SUM skips NULL and COUNT(col) counts only the
    # measured rows, so an unmeasured run drops out of a cost aggregate instead
    # of quietly deflating it — see `services.runs.run_token_usage`.
    # Characters in the rendered stage prompt at dispatch. Chars, not tokens:
    # this is exact and free, whereas a token count here would be a second
    # estimate of something the provider already reports below. Read alongside
    # those, it answers "how much of what we sent was cached" — the question
    # prompt-size work has to answer before it starts, because the invariant
    # boilerplate IS the cache prefix and shortening it can cost more than it
    # saves (see lg-workflow-integrity-498).
    prompt_chars: int | None = Field(default=None)
    input_tokens: int | None = Field(default=None)
    output_tokens: int | None = Field(default=None)
    cache_read_tokens: int | None = Field(default=None)
    cache_write_tokens: int | None = Field(default=None)
    # The model and reasoning effort actually *applied*, not the pin that was
    # configured. Effort resolves per adapter (see `services.cli_settings`) and
    # a CLI picks its own default when nothing is pinned, so the configured
    # value answers a different question than this one.
    model: str | None = Field(default=None)
    effort: str | None = Field(default=None)
    # Why the four columns above are empty when they are. NULL already says
    # "nobody measured it"; this says whether anybody could have. An adapter with
    # no usage surface is a known limitation, an adapter that should have
    # reported and did not is a defect, and the two used to look identical
    # (lg-workflow-integrity-496).
    #: Which channel carried this run's stage verdict — the typed tool call or
    #: the text sentinel. Recorded so adherence is a query rather than a grep
    #: over stdout (lg-workflow-integrity-95).
    verdict_channel: StageVerdictChannel = Field(
        default=StageVerdictChannel.UNKNOWN,
        sa_column=str_enum_column(StageVerdictChannel, StageVerdictChannel.UNKNOWN),
    )
    usage_status: RunUsageStatus = Field(
        default=RunUsageStatus.UNKNOWN,
        sa_column=str_enum_column(RunUsageStatus, RunUsageStatus.UNKNOWN),
    )
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class StageFanoutGroup(SQLModel, table=True):
    __tablename__ = "stage_fanout_groups"
    __table_args__ = (
        CheckConstraint("attempt_count >= 1", name="ck_stage_fanout_attempt_count"),
        Index("ix_stage_fanout_groups_ticket_stage", "ticket_id", "stage_key"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    orchestration_run_id: str | None = Field(
        default=None, foreign_key="orchestration_runs.id", index=True
    )
    stage_key: str
    attempt_count: int = Field(default=1, ge=1)
    pre_fanout_workflow_stage_key: str = ""
    pre_fanout_workflow_stage_status: str = StageStatus.PENDING.value
    pre_fanout_stage_map_json: str = "[]"
    pre_fanout_next_agent: str = ""
    status: StageFanoutGroupStatus = Field(
        default=StageFanoutGroupStatus.OPEN,
        sa_column=str_enum_column(StageFanoutGroupStatus, StageFanoutGroupStatus.OPEN, index=True),
    )
    outcome: StageFanoutOutcome = Field(
        default=StageFanoutOutcome.PENDING,
        sa_column=str_enum_column(StageFanoutOutcome, StageFanoutOutcome.PENDING),
    )
    # Indexed but deliberately not a foreign key: StageFanoutAttempt.group_id
    # owns the child relation, and adding a reciprocal winner FK creates the
    # same table-cycle risk as AgentRun.worktree_id.
    winner_attempt_id: str | None = Field(default=None, index=True)
    declined_reason: str = ""
    failure_summary: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    settled_at: datetime | None = None


class StageFanoutAttempt(SQLModel, table=True):
    __tablename__ = "stage_fanout_attempts"
    __table_args__ = (
        UniqueConstraint("group_id", "attempt_index"),
        CheckConstraint("attempt_index >= 0", name="ck_stage_fanout_attempt_index"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    group_id: str = Field(foreign_key="stage_fanout_groups.id", index=True)
    attempt_index: int = Field(ge=0)
    attempt_name: str = ""
    agent_run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    worktree_id: str | None = Field(default=None, foreign_key="worktrees.id", index=True)
    branch: str = ""
    status: StageFanoutAttemptStatus = Field(
        default=StageFanoutAttemptStatus.PLANNED,
        sa_column=str_enum_column(
            StageFanoutAttemptStatus, StageFanoutAttemptStatus.PLANNED, index=True
        ),
    )
    failure_details: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ReferencePage(SQLModel, table=True):
    """Global fetch-through cache for reference MCP tools.

    One row per normalized URL. 173's service owns fetch, SSRF, and TTL;
    this table is only the durable shape those later tickets write into.
    """

    __tablename__ = "reference_pages"
    __table_args__ = (UniqueConstraint("url", name="ix_reference_pages_url"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    url: str
    title: str = ""
    content_markdown: str = ""
    etag: str = ""
    last_modified: str = ""
    #: page / index / catalog — raw DevDocs JSON rows ride the same cache.
    kind: ReferencePageKind = Field(
        default=ReferencePageKind.PAGE,
        sa_column=str_enum_column(ReferencePageKind, ReferencePageKind.PAGE),
    )
    content_chars: int = 0
    hit_count: int = 0
    fetched_at: datetime = Field(default_factory=utcnow)
    created_at: datetime = Field(default_factory=utcnow)


class MemoryBriefing(SQLModel, table=True):
    """One inherited-wisdom assembly, as it actually behaved.

    Written once per stage-prompt build from the single seam in
    `agents/executors/cli.py`. `outcome` is stored, never re-derived: an
    aggregate that reclassifies these rows in SQL is a second classifier, and
    the drift between the two shows up as summary numbers that disagree with
    the rows they claim to summarise.

    On a SKIPPED row — a verify assembly, which deliberately carries no
    briefing — every counter is a placeholder zero, never a measurement.
    `store_states_json` is `'{}'` there for the same reason: no store was
    consulted, so recording three of them as anything would be a measurement
    nobody took.

    No unique constraint on `run_id`: supervised dispatch and
    `render_stage_prompt` both assemble a prompt, so two rows for one run is a
    live path rather than a double write.
    """

    __tablename__ = "memory_briefings"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_id: str = Field(foreign_key="agent_runs.id", index=True)
    #: Nullable because `AgentRun.ticket_id` is: a workspace-scoped run has no
    #: ticket, and a NOT NULL column here would make the telemetry write raise
    #: on a path it must never fail.
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    stage_key: str = ""
    assembly_source: MemoryBriefingAssembly = Field(
        default=MemoryBriefingAssembly.DISPATCH,
        sa_column=str_enum_column(MemoryBriefingAssembly, MemoryBriefingAssembly.DISPATCH),
    )
    #: No default. The caller always classifies; a default would let an
    #: unclassified row read as a healthy bucket.
    outcome: MemoryBriefingOutcome = Field(sa_column=str_enum_column(MemoryBriefingOutcome))
    #: `_injected`, not `_found`: both counters are capped (6 checkpoints, 5
    #: learnings), so they plateau. The saturation flags are what stop a flat
    #: five reading as a healthy corpus.
    checkpoints_injected: int = 0
    learnings_injected: int = 0
    checkpoints_saturated: bool = False
    learnings_saturated: bool = False
    query_had_terms: bool = False
    chars_injected: int = 0
    pre_truncation_chars: int = 0
    truncated: bool = False
    #: JSON object keyed by the three real `MemoryStoreKind` values, each
    #: mapping to a `MemoryStoreState` value.
    store_states_json: str = "{}"
    #: Sorted, comma-joined `f"{store}:{ExcName}"` tokens; `''` when none.
    store_errors: str = ""
    elapsed_ms: int = 0
    created_at: datetime = Field(default_factory=utcnow, index=True)


class RunMessage(SQLModel, table=True):
    """An operator's message to a run that is already in flight.

    Written by the API and drained by the permission bridge, which holds the
    agent's stdin open. `delivered_at` is what stops a message being injected
    twice, and what lets the UI show whether the agent has actually received it
    — a steer that was queued but never delivered is worse than none, because
    the operator believes the run was corrected.
    """

    __tablename__ = "run_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_id: str = Field(foreign_key="agent_runs.id", index=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    content: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    delivered_at: datetime | None = None


class BtwExchange(SQLModel, table=True):
    """A question put to a ticket while one of its runs is working.

    Distinct from ``RunMessage``, which is imperative and one-way: an aside
    expects an answer back and must not change the work. It is answered by a
    separate read-only observer turn rather than by the run itself, so
    ``observed_run_id`` is what the answer is *about*, not what produced it.

    The row is the durable half of the exchange. The answer is also mirrored
    into ``triage_messages`` so the ticket keeps one readable transcript, but a
    mirror cannot carry a pending state, and a turn orphaned by a restart has to
    be settleable — which is what ``status`` is for.
    """

    __tablename__ = "btw_exchanges"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    # Null when nothing was running: an aside asked against an idle ticket is
    # still an aside, and refusing it would make the composer behave differently
    # for no reason the operator can see.
    observed_run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    question: str = ""
    answer: str = ""
    status: BtwStatus = Field(
        default=BtwStatus.PENDING,
        sa_column=str_enum_column(BtwStatus, BtwStatus.PENDING, index=True),
    )
    error: str = ""
    # Set when the question was also written into the live run's stdin. Nothing
    # here records what the run said back — that lands in its own log.
    escalated_at: datetime | None = None
    # Set when the operator dismissed the card. Soft, because the question was
    # really asked and — once escalated — really reached the run: the row is the
    # record of that, and only the chat mirror is removed. Deleted rows are
    # excluded from every listing, so nothing downstream has to remember to.
    deleted_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    answered_at: datetime | None = None


class Artifact(SQLModel, table=True):
    __tablename__ = "artifacts"
    __table_args__ = (
        # Readers ask for one kind on a set of tickets. With only the two
        # single-column indexes SQLite searched by `kind`, reading every
        # evidence row in the database to answer for a handful of tickets.
        Index("ix_artifacts_ticket_id_kind", "ticket_id", "kind"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id")
    kind: str = Field(index=True)  # diff | log | test | context | evidence
    title: str = ""
    content_json: str = "{}"
    # What an `evidence` artifact proves, and the commit it proves it against.
    # Evidence regenerated before the last source edit is stale, so the sha is
    # what lets a verifier tell proof from a leftover.
    evidence_kind: str = ""
    commit_sha: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class RunLogLine(SQLModel, table=True):
    """One line of a run's live log, appended rather than rewritten.

    The log used to live entirely in `artifacts.content_json` as a single JSON
    blob rewritten IN FULL on every flush. A 78-minute run rewrote it ~11,700
    times, the later writes carrying a 320KB payload each, and one of those
    writes lost a "database is locked" race and took the orchestration with it
    (lg-workflow-integrity-687). Appending a row costs one line's worth of
    write no matter how long the run has been going.

    `seq` is per-run and assigned by the writer, so ordering never depends on
    timestamp collisions within a busy second.
    """

    __tablename__ = "run_log_lines"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_id: str = Field(foreign_key="agent_runs.id", index=True)
    seq: int = Field(index=True)
    time: str = ""
    tag: str = ""
    text: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Approval(SQLModel, table=True):
    __tablename__ = "approvals"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    # Null for workspace-scoped approvals raised by Home Baxter chat.
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    kind: ApprovalKind = Field(
        default=ApprovalKind.WORKFLOW_GATE,
        sa_column=str_enum_column(ApprovalKind, ApprovalKind.WORKFLOW_GATE),
    )
    title: str
    level: str = "medium"
    stage_key: str = ""
    impact: str = ""
    checklist_json: str = "[]"
    permission_request_id: str = ""
    tool_name: str = ""
    tool_input_json: str = "{}"
    cli_adapter: str = ""
    cli_session_id: str = ""
    response_json: str = "{}"
    status: ApprovalStatus = Field(
        default=ApprovalStatus.PENDING,
        sa_column=str_enum_column(ApprovalStatus, ApprovalStatus.PENDING),
    )
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: datetime | None = None
    # Who/what resolved this approval — "automation" for an auto_approve-mode
    # gate resolution, "" for a human clicking approve in the inbox. Absence of
    # an approvals row must never be the only record of an auto-approval, so
    # every auto-resolved gate still gets a row here, distinguishable from a
    # human sign-off by this column.
    resolved_by: str = ""
    resolving_orchestration_run_id: str | None = Field(
        default=None, foreign_key="orchestration_runs.id", index=True
    )


class TriageMessage(SQLModel, table=True):
    __tablename__ = "triage_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    role: str = Field(index=True)  # user | assistant | system
    content: str = ""
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id")
    # Ordered ChatPart JSON (see chat_primitives). Empty when the turn is plain text.
    parts_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)


class DomainEvent(SQLModel, table=True):
    __tablename__ = "domain_events"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    # No default: every event states its own type.
    type: EventType = Field(sa_column=str_enum_column(EventType))
    workspace_id: str | None = Field(default=None, foreign_key="workspaces.id")
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id")
    artifact_id: str | None = Field(default=None, foreign_key="artifacts.id")
    payload_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)


class StudioAgent(SQLModel, table=True):
    __tablename__ = "studio_agents"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    role_body: str = ""
    default_model: str = ""
    timeout: int = Field(default=600, ge=30)
    default_skill: str = ""
    mcp_enabled: bool = Field(default=True)
    mcp_tools_json: str = "[]"
    gate_checks_json: str = "[]"
    handoff_checks_json: str = "[]"
    # StudioAgentToolGrants: which tools this agent may reach at all, as opposed
    # to mcp_tools_json (which Loregarden tools it is offered) and the
    # auto-approve policy (which of them run unattended).
    tool_grants_json: str = "{}"
    # Current head version; every edit bumps this and appends a StudioAgentVersion.
    version: int = Field(default=1)
    # True for seeded (registry-origin) agents; a provenance badge, not an edit gate.
    built_in: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class StudioAgentVersion(SQLModel, table=True):
    """Append-only snapshot of a studio agent at each edit. History is never
    mutated; a restore appends a new version equal to an old snapshot."""

    __tablename__ = "studio_agent_versions"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    agent_id: str = Field(foreign_key="studio_agents.id", index=True)
    version: int
    snapshot_json: str = "{}"
    created_by: str = ""  # seed | studio-ui | api
    change_note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Skill(SQLModel, table=True):
    __tablename__ = "skills"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    body: str = ""
    required_capabilities_json: str = "[]"
    pack_id: str | None = None
    pack_commit: str | None = None
    upstream_name: str | None = None
    version: int = Field(default=1)
    built_in: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SkillVersion(SQLModel, table=True):
    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "version"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    skill_id: str = Field(foreign_key="skills.id", index=True)
    version: int
    snapshot_json: str = "{}"
    created_by: str = ""
    change_note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class StudioWorkflow(SQLModel, table=True):
    __tablename__ = "studio_workflows"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    stages_json: str = "[]"
    transitions_json: str = "[]"
    #: The draft of `WorkflowTemplate.gate_commands_json`; copied on publish.
    gate_commands_json: str = Field(default="[]", sa_column_kwargs={"server_default": "[]"})
    published_template_id: str | None = Field(default=None, foreign_key="workflow_templates.id")
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TicketDependency(SQLModel, table=True):
    """A directed "waits for" edge between two tickets: ``ticket_id`` depends on
    ``depends_on_ticket_id`` and should run after it is complete. Ordering is
    best-effort (it steers subtree run order; it does not hard-block a standalone
    run). Edges are kept acyclic, and cannot wait on an ancestor, by
    TicketDependencyService.add_dependency.
    """

    __tablename__ = "ticket_dependencies"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    depends_on_ticket_id: str = Field(foreign_key="tickets.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    created_by: str = ""


class TicketRelation(SQLModel, table=True):
    """A symmetric "see also" link between two tickets. Unlike TicketDependency
    it carries no ordering and never blocks: it exists so an operator or agent
    reading one ticket finds the others that share its context.

    Stored once per pair with ``ticket_id < related_ticket_id`` (canonical order,
    enforced by TicketRelationService) so the same pair cannot be inserted twice
    under two spellings.
    """

    __tablename__ = "ticket_relations"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    related_ticket_id: str = Field(foreign_key="tickets.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)
    created_by: str = ""


class TicketDiffComment(SQLModel, table=True):
    """Inline code review comment anchored to a line in a ticket's git diff."""

    __tablename__ = "ticket_diff_comments"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    file_path: str = Field(index=True)
    line_index: int = Field(index=True)
    line_kind: str = Field(default="c")
    content: str
    resolved: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)
    created_by: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class BranchDiffComment(SQLModel, table=True):
    """Inline code review comment anchored to a line in a branch diff."""

    __tablename__ = "branch_diff_comments"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    branch: str = Field(index=True)
    file_path: str = Field(index=True)
    line_index: int = Field(index=True)
    line_kind: str = Field(default="c")
    content: str
    resolved: bool = Field(default=False)
    created_at: datetime = Field(default_factory=utcnow)
    created_by: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class BranchTriageMessage(SQLModel, table=True):
    """Triage chat message scoped to a workspace git branch."""

    __tablename__ = "branch_triage_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    branch: str = Field(index=True)
    role: str = Field(index=True)  # user | assistant | system
    content: str = ""
    # pending | complete | failed. An assistant row is written as `pending` before the
    # turn runs and settled by the background worker, so an interrupted turn is
    # recoverable from the database rather than lost with the request.
    status: str = Field(default="complete", index=True)
    # Ordered ChatPart JSON (see chat_primitives). Empty when the turn is plain text.
    parts_json: str = "[]"
    # Set on assistant turns so their background lifecycle and approval prompts
    # are tied to the workspace-scoped AgentRun that owns the live CLI process.
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class BaxterChatSession(SQLModel, table=True):
    """One Home Baxter conversation. Many per workspace, listed in the archive."""

    __tablename__ = "baxter_chat_sessions"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    # The workspace that owns a workspace-scoped thread. For a global thread it
    # is the host whose checkout the CLI runs in (see `baxter_chat_scope`).
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    scope: BaxterChatScope = Field(
        sa_column=str_enum_column(BaxterChatScope, BaxterChatScope.WORKSPACE, index=True)
    )
    # The initiative a global thread is focused on, or None for an unfocused one.
    # Always None on a workspace-scoped thread.
    initiative_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    # The ticket this thread's feature loop builds, or None when it runs none.
    feature_ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    # What the thread is for; a research thread gets read-only tools (see
    # `services.baxter_chat_research`).
    mode: ChatThreadMode = Field(sa_column=str_enum_column(ChatThreadMode, ChatThreadMode.GENERAL))
    # Derived from the first operator message unless the operator renames it.
    title: str = ""
    runtime_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)
    # Ordering key for the archive: bumped by every turn, not by a rename.
    updated_at: datetime = Field(default_factory=utcnow, index=True)


class BaxterChatMessage(SQLModel, table=True):
    """Home Baxter chat message, persisted so a reload does not lose the thread."""

    __tablename__ = "baxter_chat_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    session_id: str = Field(foreign_key="baxter_chat_sessions.id", index=True)
    role: str = Field(index=True)  # user | assistant | system
    content: str = ""
    # pending | complete | failed, as on BranchTriageMessage: the assistant row is
    # written pending before the turn runs, so an interrupted turn is recoverable
    # from the database rather than lost with the request.
    status: str = Field(default="complete", index=True)
    # Ordered ChatPart JSON (see chat_primitives). Empty when the turn is plain text.
    parts_json: str = "[]"
    # The skill the operator picked from the composer's `/` menu for this turn,
    # or "" for an ordinary message. Recorded on the user row because that is
    # whose choice it was; the assistant row is what the choice produced.
    skill_name: str = ""
    # Files uploaded with a user turn (see services.chat_attachments), as JSON.
    attachments_json: str = "[]"
    # Set on assistant turns so a continuation can bind the Home row to the
    # AgentRun the control plane minted for it. Origin acting turns stamp it
    # in `_start_run` when that run is minted, before the CLI can register.
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class ComposerNote(SQLModel, table=True):
    """A post-it written from the composer's `/note` command.

    Workspace-scoped rather than session-scoped: a note exists to outlive the
    conversation it was written beside, and "send this into a new chat" is one
    of the two things it can do.
    """

    __tablename__ = "composer_notes"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    body: str = ""
    # When the note was last sent into a conversation, or None while unsent.
    # Kept rather than deleting on send: a note is a draft you may send twice.
    sent_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow, index=True)


class ChatTurnThinking(SQLModel, table=True):
    """The reasoning a chat turn is producing, while it is producing it.

    Keyed by the turn id every chat surface already publishes as
    ``active_turn_id`` — the pending assistant row for Home, branch and studio
    chat, the ``AgentRun`` for ticket triage. One table keyed by that serves all
    four; a column on each of the four message tables would not.

    This row is the durable copy, not the transport. The websocket carries the
    same text as it arrives; a reader who connects late, or reloads mid-turn,
    reads it from here instead of watching an empty panel until the next event.
    It lives exactly as long as the turn: when the turn settles, the transcript
    folds into that message's ``parts_json`` as a thinking part and the row goes.
    """

    __tablename__ = "chat_turn_thinking"

    turn_id: str = Field(primary_key=True)
    #: Reasoning and tool activity, interleaved in arrival order.
    content: str = ""
    #: The reply as it is being written. Transient, unlike ``content``: the
    #: settled message is the real copy, so this is never folded into it — it
    #: exists so a turn that produces no reasoning (read-only turns emit an
    #: empty thinking block) still has something live to show.
    answer: str = ""
    #: The one-line "what is it doing right now" header, e.g. "Read src/app.tsx".
    activity: str = ""
    #: Monotonic within a turn, so a frame that arrives out of order is dropped
    #: by the client rather than rewinding the transcript on screen.
    seq: int = 0
    updated_at: datetime = Field(default_factory=utcnow, index=True)


class TicketStudioSession(SQLModel, table=True):
    __tablename__ = "ticket_studio_sessions"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    title: str = ""
    brief: str = ""
    parent_ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    status: TicketStudioSessionStatus = Field(
        default=TicketStudioSessionStatus.DRAFT,
        sa_column=str_enum_column(
            TicketStudioSessionStatus, TicketStudioSessionStatus.DRAFT, index=True
        ),
    )
    draft_json: str = "[]"
    summary: str = ""
    clarifying_questions_json: str = "[]"
    clarifying_answers_json: str = "[]"
    runtime_json: str = "{}"
    is_preview: bool = Field(default=False)
    imported_tickets_json: str = "[]"
    # Ids of the workspace reference repos this session scopes against, and the
    # survey findings the scoper produced from them (see ReferenceRepo).
    reference_repo_ids_json: str = "[]"
    survey_json: str = "[]"
    # The workspaces this plan spans (validated against `workspaces` on write;
    # the session's own is always one of them), the approved planning-document
    # index, and the commit ledger. The ledger is
    # `{"items": {ref: external_id}, "edges": [...], "total_items", "total_edges"}`
    # and is written per item and per edge as the commit lands them, so a
    # concurrent session read sees the progress a half-commit's recovery needs.
    plan_workspaces_json: str = "[]"
    documents_json: str = "[]"
    commit_ledger_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ReferenceRepo(SQLModel, table=True):
    """A third-party repo cloned locally so the scoper can read it alongside the
    workspace repo. Workspace-scoped and reusable: the clone is cached on disk and
    any number of ticket studio sessions can attach the same row."""

    __tablename__ = "reference_repos"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    url: str = ""
    slug: str = Field(default="", index=True)  # host/owner/name
    name: str = ""
    local_path: str = ""
    default_branch: str = ""
    head_sha: str = ""
    notes: str = ""
    last_synced_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class TicketStudioMessage(SQLModel, table=True):
    __tablename__ = "ticket_studio_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    session_id: str = Field(foreign_key="ticket_studio_sessions.id", index=True)
    role: str = Field(index=True)  # user | assistant | system
    content: str = ""
    # pending | complete | failed, as on BranchTriageMessage and BaxterChatMessage.
    status: str = Field(default="complete", index=True)
    # Which scoper turn this is: chat | clarify | bootstrap_clarify | scope. It
    # selects the prompt AND how the reply is applied to the session, so the
    # background worker can finish a turn it did not start.
    turn_mode: str = ""
    # The draft ref a scope turn expands, "" for a whole-draft replace. On the
    # TURN rather than the request, for the same reason `turn_mode` is: the
    # background worker folds the reply in and has to know which of the two this
    # was, or a merge turn silently replaces the whole plan.
    expand_ref: str = ""
    # Ordered ChatPart JSON (see chat_primitives). Empty when the turn is plain text.
    parts_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)


class View(SQLModel, table=True):
    """A user-composed workspace of containers — a flex grid or a canvas.

    Carries no rank of its own: a view's place in the sidebar lives on
    ``SidebarEntry``, which ranks views and pinned built-in pages in one list.
    """

    __tablename__ = "views"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    kind: ViewKind = Field(
        default=ViewKind.FLEX_GRID,
        sa_column=str_enum_column(ViewKind, ViewKind.FLEX_GRID),
    )
    title: str = ""
    icon: str = ""
    #: A validated `view_layout.ViewLayout`, serialized. Never written unparsed:
    #: a malformed layout is a view that cannot be opened to be repaired.
    layout_json: str = "{}"
    #: A validated `view_viewport.ViewViewport`, serialized — where the view was
    #: last looked at. Its own column rather than a key in the layout: a pan or a
    #: zoom step writes here without touching the capped layout column, and the
    #: two are independently settable. `'{}'` means no stored position, which is
    #: a legal state and what every view composed before 480 holds.
    viewport_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SidebarEntry(SQLModel, table=True):
    """One row of the sidebar, holding either a view or a pinned built-in page.

    One table rather than two so the two kinds share a single ranking — a pinned
    page can sit between two views, and neither kind can drift out of the
    other's ordering.
    """

    __tablename__ = "sidebar_entries"
    __table_args__ = (
        # Pinning a page twice is the same request twice. A select-then-insert
        # cannot see a concurrent peer's uncommitted row, so the rule is the
        # database's. It is expressible as a plain UNIQUE only because a view
        # entry's `page_key` is NULL rather than '': SQLite counts NULLs as
        # distinct, so view entries do not all collide on one blank key.
        UniqueConstraint("workspace_id", "page_key", name="uq_sidebar_entries_page"),
        # Two entries sharing one rank is corruption, not a tie to break at read
        # time. The constraint's backing index is also the composite every query
        # wants — they all filter by workspace first and then order by position.
        UniqueConstraint("workspace_id", "position", name="uq_sidebar_entries_position"),
        # And the same rule for the other half. A view is ranked by exactly one
        # entry: a second one would list the view twice and give it two places in
        # an ordering that is supposed to be total.
        UniqueConstraint("workspace_id", "view_id", name="uq_sidebar_entries_view"),
        # An entry holds a page or a view, never both and never neither. Without
        # this an all-NULL row is legal and renders as nothing, and a both-set
        # row is an entry whose kind the columns disagree about.
        CheckConstraint(
            "(page_key IS NULL) <> (view_id IS NULL)",
            name="ck_sidebar_entries_one_half",
        ),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    position: int = Field(default=0)
    entry_kind: SidebarEntryKind = Field(
        default=SidebarEntryKind.VIEW,
        sa_column=str_enum_column(SidebarEntryKind, SidebarEntryKind.VIEW),
    )
    #: The built-in page this entry pins, from the frontend's `AppPage` union —
    #: a vocabulary owned by the client, not by the control plane. NULL on a
    #: view entry.  # py-org: allow-string
    page_key: str | None = None
    #: The view this entry ranks, or NULL on a pinned page. NULL rather than ''
    #: because '' is not a view id, and because it is what lets
    #: `uq_sidebar_entries_view` ignore pinned pages instead of colliding every
    #: one of them on a blank. The declared foreign key is enforced (`PRAGMA
    #: foreign_keys=ON`, set on every connection in `db.session`), so this
    #: column can only ever name a view that exists — which is also why a view
    #: and its entry have to be written in that order. The flat wire shape is
    #: `entry_payload`'s job.
    view_id: str | None = Field(default=None, foreign_key="views.id")
    #: Whether the sidebar draws this entry in its Pinned section rather than in
    #: Tabs. A flag on the entry rather than a third `entry_kind`, because
    #: pinning is a property of a tab, not a different sort of tab — the kind
    #: already answers "which half of the row is set", and the CHECK constraint
    #: enforces that answer. Every entry that predates pinned views is `False`,
    #: which is where an existing tab belongs.
    pinned: bool = Field(default=False)
