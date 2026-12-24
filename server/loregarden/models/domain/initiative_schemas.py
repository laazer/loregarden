"""Read models for initiatives — the cross-workspace parent above milestones.

An initiative's children live in different workspaces, so no workspace-scoped
ticket list or tree can show one whole. These views are assembled without a
workspace filter and name each milestone's workspace instead.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.models.domain.autopilot_timing import AutopilotSchedule, AutopilotStop
from loregarden.models.domain.drive_schemas import DriveView
from loregarden.models.domain.enums import TicketState
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole
from loregarden.models.domain.plan_enums import (
    AutopilotAction,
    ForecastBasis,
    NodeStatus,
    ProposalSource,
    ScheduleMode,
    ScheduleStatus,
)
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.models.domain.work_kinds import WorkKind
from loregarden.models.domain.wrong_result_enums import DiscoveredBy, OutcomeReading
from pydantic import BaseModel, ConfigDict, Field


class InitiativeMilestoneView(BaseModel):
    """A top-level ticket of an initiative: a milestone, a sprint's feature or
    bug, or a member it tracks without parenting (`initiative_coverage`)."""

    id: str
    external_id: str
    title: str
    state: TicketState
    workspace_slug: str
    work_item_type: WorkItemType
    #: Tracked by membership; it still lives in its own tree.
    member: bool
    #: For a member, the milestone it lives under; "" when none, and for children.
    home_milestone: str


class InitiativeProgress(BaseModel):
    #: Milestones in `done` or `wont_do` — the same resolution the rollup uses.
    resolved: int
    total: int


class AutopilotTicketRef(BaseModel):
    id: str
    external_id: str
    title: str


class InitiativeView(BaseModel):
    id: str
    external_id: str
    title: str
    description: str
    state: TicketState
    priority: int
    milestones: list[InitiativeMilestoneView]
    progress: InitiativeProgress
    #: Distinct workspaces the milestones live in, sorted.
    workspaces: list[str]
    #: The initiative's own plan has its autopilot on (`InitiativePlan.autopilot`).
    autopilot: bool
    #: Running orchestrations anywhere it covers (`initiative_activity`).
    agents_running: int
    #: The tickets those runs work, longest-running first, each once.
    active_tickets: list[AutopilotTicketRef]


class WorkspacePace(BaseModel):
    """How fast one workspace's share of an initiative is finishing."""

    workspace_slug: str
    #: Resolved work items per day over the window; null when none resolved.
    per_day: float | None
    #: Work items resolved inside the window — the sample `per_day` stands on.
    completed: int
    basis: ForecastBasis


class MilestoneSchedule(BaseModel):
    id: str
    external_id: str
    title: str
    state: TicketState
    workspace_slug: str
    work_item_type: WorkItemType
    #: A member the initiative tracks, rather than a child it parents.
    member: bool
    plan_order: int
    target_date: date | None
    #: When its last open item lands, scheduled through the dependency graph
    #: (`services.initiative_graph`). Null when any item cannot be priced.
    forecast_date: date | None
    #: The date the plan shows: the target in a fixed plan, the forecast in a
    #: rolling one.
    planned_date: date | None
    #: Forecast minus target, in days. Positive is late.
    drift_days: int | None
    status: ScheduleStatus
    basis: ForecastBasis
    #: Open work items under the milestone, and all of them.
    remaining: int
    total: int
    #: Open items by graph status: ready, running, waiting, needs_person, blocked.
    counts: dict[NodeStatus, int]
    #: Items whose duration was the plan's median, not a measurement.
    assumed: int


class ScheduleTargetInput(BaseModel):
    """One row of a schedule edit or proposal.

    Omitting ``target_date`` leaves the date as it is; sending null clears it.
    """

    ticket_id: str
    target_date: date | None = None
    #: Null or omitted keeps the current order.
    plan_order: int | None = None


class ScheduleProposalView(BaseModel):
    id: str
    source: ProposalSource
    mode: ScheduleMode | None
    rationale: str
    #: `ScheduleTargetInput` rows as sent: a key that is absent was not proposed.
    items: list[dict[str, Any]]
    created_at: datetime


class BaselinePiece(BaseModel):
    """One piece as the baseline froze it (`lg-cycles-one-2852` AC2).

    A snapshot, not a reference: growth is measured against what was accepted,
    so a later edit to the ticket's estimate must not move the baseline it was
    compared against. `lg-construction-view-2899` adds fields here.
    """

    ticket_id: str
    kind: WorkKind
    estimate_low_cycles: int | None
    estimate_high_cycles: int | None
    #: An unknown region with a risk record and no runnable work yet. It
    #: legitimately carries no estimate, and is still an unestimated piece.
    is_conceptual: bool = False


class AppetiteView(BaseModel):
    """The appetite in force, and the original it is still measured against.

    Rows are append-only, so `cycles` is version max(n) and `original_cycles`
    is version 1. The circuit breaker in `lg-scope-control-2855` measures
    against the original, never against a rebaselined number.
    """

    cycles: int
    version: int
    original_cycles: int
    original_version: int
    source: AppetiteSource
    note: str = ""
    #: When a baseline first froze this appetite; ``None`` while none exists.
    #: What the band's "Frozen when the blueprint was accepted on <day>"
    #: sentence reads — non-null before acceptance would show that sentence
    #: while the appetite is still editable.
    frozen_at: datetime | None = None


class BaselinePreview(BaseModel):
    """The baseline comparison over the **current** coverage, written nowhere.

    What the accept-blueprint dialog states before anything is written (AC10).
    The client is forbidden from computing a comparison of its own, and
    `baseline` is null until acceptance, so this is where that sentence reads
    its numbers from.
    """

    piece_count: int
    #: Both bounds are ``None`` whenever ANY piece carries no estimate — not
    #: "the sum of the ones that have figures". `run_token_usage`'s rule
    #: applied to estimates: it makes a 0-0 range beside unestimated pieces
    #: *unrepresentable* rather than merely forbidden in the component, which
    #: matters because 0 of 3510 live tickets carry an estimate.
    estimate_low_total: int | None
    estimate_high_total: int | None
    unestimated_pieces: int
    #: Exactly ``unestimated_pieces == 0``. Anything looser would give the
    #: client a second answer to "can this be compared".
    comparable: bool
    #: Only when comparable, and only on the **low** bound: a range of 4-40
    #: against an appetite of 10 might still come in at 4.
    exceeds_appetite: bool


class BaselineView(BaselinePreview):
    """An accepted baseline: the snapshot, and what has been added since it."""

    version: int
    accepted_at: datetime
    #: Pieces the current coverage holds that the snapshot does not name.
    #: Counted that way, not as a difference of totals, so a baselined piece
    #: that is later removed cannot report "-1 pieces added".
    pieces_added_since: int = 0


class AppetiteState(BaseModel):
    """One read answering the Appetite band's whole question.

    Every surface — the plan page, the REST reads, the MCP plan tool — renders
    these fields, so no two of them can disagree about "is this inside the
    appetite".
    """

    #: ``None``, never an appetite of 0, when none is set. All seven live
    #: initiatives are in that state, and "no appetite set" is a different
    #: sentence from "0 cycles".
    appetite: AppetiteView | None
    #: Cycles spent over the initiative's current coverage. A float, never
    #: ``None``: an initiative covering nothing has really spent nothing.
    cycles_spent: float
    baseline: BaselineView | None
    baseline_preview: BaselinePreview | None


class InitiativeCyclesView(BaseModel):
    """`GET /api/initiatives/{id}/cycles` — spend, and how complete it is."""

    initiative_id: str
    cycles_spent: float
    piece_count: int
    #: Covered pieces with no cycle figure, reported beside the sum rather
    #: than folded into it as zero.
    unknown_pieces: int


class AppetiteSet(BaseModel):
    """`POST /api/initiatives/{id}/appetite`. The dialog sends cycles and a why."""

    cycles: int
    note: str = ""
    #: Defaults to the operator's edit, which a frozen appetite refuses. The
    #: replan review (`lg-scope-control-2855`) is the one source that passes.
    source: AppetiteSource = AppetiteSource.OPERATOR_EDIT


class LedgerItem(BaseModel):
    id: str
    external_id: str
    title: str


class DoneLedgerView(BaseModel):
    """The plan's leaves, each in the one bucket that says how far it got.

    Built by `services.initiative_done_ledger`; the buckets sum to ``total``.
    """

    #: Done, and a commit on the base holds it.
    on_base: list[LedgerItem] = []
    #: Done and landed on its tree's branch; the tree is not on the base yet.
    landed_not_on_base: list[LedgerItem] = []
    #: Done with no landing recorded: rolled up, delivered by a PR outside the
    #: pipeline, or closed without delivering. A question to check, not a verdict.
    done_not_landed: list[LedgerItem] = []
    #: Closed as won't-do: settled, carries no delivery.
    dropped: list[LedgerItem] = []
    #: Open leaves by plan status.
    open_by_status: dict[NodeStatus, list[LedgerItem]] = {}
    total: int = 0
    open_count: int = 0
    #: Nothing open and nothing done that the base does not hold. False for an empty plan.
    finished: bool = False


class FrictionLoopRow(BaseModel):
    """One loop under the initiative, as the Friction tab's table renders it.

    Counts only — a loop's individual evidence records are fetched per loop on
    expand (`GET /api/initiatives/{id}/friction/loops/{loop_key}/evidence`) and
    are NEVER embedded here: the plan is polled every 30 seconds and the largest
    initiative's subtree already holds 14,511 artifacts.
    """

    #: What the evidence endpoint is addressed by. A row carrying only the
    #: readable name cannot be expanded at all.
    loop_key: str
    loop: str
    role: FrictionRole
    #: `ALLOWED_EXITS[role][0]` unless the filing proposed a later one and said
    #: why: the cheapest exit in the ladder that could still close this loop.
    cheapest_exit: FrictionExit
    #: The REST of that role's ladder behind it, cheapest first — a slice of
    #: `ALLOWED_EXITS[role]`, never the whole enum. Rendered muted.
    later_exits: list[FrictionExit] = []
    #: Filings on tickets inside this initiative's own plan graph, and only those.
    evidence_count: int = 0
    last_seen_at: datetime


class FrictionGroup(BaseModel):
    """The loops one workspace owns the fix for.

    Groups are the distinct `proposed_owner_workspace` values among the
    initiative's loops: a workspace the initiative reaches but which owns no
    loop produces no group at all, and a loop owned by a workspace outside the
    initiative still gets its own.
    """

    workspace_slug: str
    #: The heading's count, and always `len(loops)`.
    loop_count: int = 0
    #: Evidence count descending, then `last_seen_at` descending, then `loop_key`.
    loops: list[FrictionLoopRow] = []


class FrictionIncompleteRow(BaseModel):
    """A record that named no outside judge, no improvement metric, or neither.

    Never a loop row: it appears as one line above the groups instead, so the
    operator can go and repair it. `ticket_external_id` is the EARLIEST filing's
    ticket when the loop has more than one — the spec orders `incomplete` by
    that field, and the first filing is the one that reads as where the loop
    came from.
    """

    loop: str
    #: Which of `outside_judge` / `improvement_metric` is unanswered.
    missing: list[str] = []
    ticket_external_id: str


class FrictionRollUp(BaseModel):
    """Which loops under this initiative keep forcing a person to step in, how
    often, and which workspace owns the fix — the one sentence the tab answers.

    Computed in `initiative_plan_service.plan_view`, the seam `done_ledger` and
    `drive` ride, so `GET /api/initiatives/{id}/plan` and
    `loregarden_get_initiative_plan` return the same answer and there is no
    second read tool.
    """

    #: Loop count descending, then slug ascending.
    groups: list[FrictionGroup] = []
    #: Ordered by `ticket_external_id`, then loop name.
    incomplete: list[FrictionIncompleteRow] = []
    #: The loop ROWS the panel renders, incomplete records excluded — AC8's
    #: filter announces "<n> of <total> loops", and a denominator the rows can
    #: never reach never reads 1:1.
    total_loops: int = 0


class FrictionEvidenceRecord(BaseModel):
    """One filing of one loop, as the expanded disclosure renders it.

    Carries the filing ticket's external id and title, not only its UUID: AC9
    says each evidence record links its filing ticket, and a row rendered from
    the UUID alone shows the operator a hex string where the ticket's own name
    belongs.
    """

    ticket_id: str
    ticket_external_id: str
    ticket_title: str
    #: As the caller spelled it; a run the control plane does not know is stored.
    run_id: str = ""
    what_was_manual: str = ""
    should_the_system_have_handled_it: bool = False
    #: A LATER filing whose role, exit or owner workspace differed from the
    #: loop's, naming each differing field and this filing's value. Never shown
    #: above the groups: it is not incompleteness and moves no loop out of the
    #: roll-up.
    disagreement: str = ""
    created_at: datetime


class FrictionEvidenceList(BaseModel):
    """`GET /api/initiatives/{initiative_id}/friction/loops/{loop_key}/evidence`.

    Scoped exactly as `FrictionLoopRow.evidence_count` is, so `len(evidence)`
    equals that loop's count in the same plan payload.
    """

    loop_key: str
    loop: str
    #: `created_at` descending, then `ticket_external_id` ascending.
    evidence: list[FrictionEvidenceRecord] = []


class WrongResultRow(BaseModel):
    """One wrong result under the initiative, as the Outcome tab's table renders it.

    A correctness defect in work the pipeline already COMPLETED. The twin of
    `FrictionLoopRow` and never the same row — that one counts effort, this one
    counts outcome, and the whole instrument exists because the first could not
    see the second.

    Every field here is asserted field by field by the roll-up's suite rather
    than by model shape, because a field present on the schema and never
    populated renders identically to one that is absent.
    """

    #: The defect's identity: the normalized statement, scoped to its ticket.
    #: Also the row order's tie-break, so the order is TOTAL.
    result_key: str
    ticket_id: str
    #: The ticket's own name, not only its UUID: the row links
    #: `ticketPath(ticket_external_id)`, and a hex string links nowhere a person
    #: recognises.
    ticket_external_id: str
    what_was_wrong: str
    #: The ticket's own criterion text, or `""` when NO criterion covered the
    #: defect. That blank is the point rather than missing data: the panel
    #: renders it "No criterion covered it" and the uncovered-only filter
    #: selects by it. The server leaves it blank and counts it, and never
    #: invents a word for it.
    criterion: str = ""
    #: `run:<run_code>` | `operator` | `control_plane` — `settled_by`'s spelling
    #: verbatim, so the join to the settlement that claimed the criterion met is
    #: not a guess.
    completed_by: str
    discovered_by: DiscoveredBy
    how_discovered: str = ""
    #: Carried as its own answer, never encoded in `discovered_by`.
    could_a_check_have_caught_it: bool = False
    first_seen_at: datetime


class WrongResultGroup(BaseModel):
    """The wrong results one workspace owns the fix for.

    Unlike a friction loop, a wrong result carries no proposed owner: the defect
    is in work a particular ticket delivered, so the workspace that owns the fix
    is that ticket's workspace. Measured on the live database 2026-12-16, the
    largest plan graph (init-tinkercg-build-1) holds 393 descendants over 4
    workspaces, 145 done — so the table's ceiling is ~145 rows in 4 groups.
    """

    workspace_slug: str
    #: The heading's count, and always `len(results)`.
    result_count: int = 0
    #: `first_seen_at` descending, then `result_key` ascending. TOTAL, because
    #: the panel polls this every 30 seconds and the client re-sorts with the
    #: same tie-break.
    results: list[WrongResultRow] = []


class OutcomeWindowCounts(BaseModel):
    """One window's counts. Both windows carry all four, and no zero is suppressed.

    An absent count and a zero count render the same way in a template that
    tests truthiness, and the empty state is the one this surface ships in.
    """

    #: The EFFORT count, which acceptance criterion 6 forbids reporting alone.
    #: Friction FILINGS in the window, not `FrictionRollUp.total_loops` — that
    #: is a lifetime loop count with no time dimension, and these are added
    #: beside it rather than substituted for it.
    friction_records: int = 0
    wrong_results: int = 0
    uncovered_by_any_criterion: int = 0
    #: Tickets in the plan graph that ENTERED `wont_do` or `parked` in the
    #: window, read from the state-change event: a parked ticket has no
    #: `resolved_at` to date it by, so the ticket row cannot answer it at all.
    abandoned: int = 0


class OutcomeRollUp(BaseModel):
    """What this initiative completed that turned out to be wrong, and whether its
    falling friction count is progress or abandonment — the one sentence the tab answers.

    Computed in `initiative_plan_service.plan_view`, the seam `friction`,
    `done_ledger` and `drive` ride, so `GET /api/initiatives/{id}/plan` and
    `loregarden_get_initiative_plan` return the same answer and there is no
    second read tool to drift from it.

    `reading` is the SERVER's word and the client derives none of its own: a
    second derivation is a second answer to one number, and the two disagree the
    day the rule changes. It is REQUIRED and undefaulted — a defaulted reading
    is a word nobody decided, which is the unfalsifiable signal this instrument
    replaces.
    """

    #: Result count descending, then slug ascending.
    groups: list[WrongResultGroup] = []
    #: Every record in the plan graph, whatever its age — what the filter
    #: announces "<n> of <total>" against.
    total_results: int = 0
    #: LIFETIME, like `total_results`: the uncovered-only filter narrows the
    #: whole table, so a windowed denominator here would announce "2 of 1".
    #: The windowed pair below is what `reading` is computed from.
    uncovered_by_any_criterion: int = 0
    #: `initiative_forecast.WINDOW_DAYS`, the same window the plan page already
    #: prints for pace, so both counts on the page are over one span.
    window_days: int = 0
    current: OutcomeWindowCounts = OutcomeWindowCounts()
    previous: OutcomeWindowCounts = OutcomeWindowCounts()
    #: Required: no transport may return the friction count with the outcome
    #: signal absent, and no panel may fall through to a word nobody chose.
    reading: OutcomeReading


class InitiativePlanView(BaseModel):
    id: str
    external_id: str
    title: str
    description: str
    state: TicketState
    mode: ScheduleMode
    notes: str
    target_date: date | None
    forecast_date: date | None
    planned_date: date | None
    drift_days: int | None
    status: ScheduleStatus
    #: Open milestones with no forecast; when non-zero the initiative's
    #: forecast is null rather than the latest of the ones that could be priced.
    unforecast_milestones: int
    milestones: list[MilestoneSchedule]
    paces: list[WorkspacePace]
    #: The trailing window, in days, every pace was measured over.
    window_days: int
    pending_proposal: ScheduleProposalView | None
    #: Every ticket in the graph — the initiative's work and outside prerequisites.
    nodes: list[PlanNodeView]
    #: Ticket ids on the critical path, first to last.
    critical_path: list[str]
    #: Ticket ids caught in a dependency cycle (cannot be scheduled).
    cyclic: list[str]
    lanes: list[str]
    autopilot: AutopilotView
    #: The Appetite band's four rows, on the query the page already runs
    #: (AC8.1) rather than on a second fetch. `appetite` and `baseline` are
    #: null until each is set; `cycles_spent` is always a number.
    appetite: AppetiteView | None = None
    cycles_spent: float = 0.0
    baseline: BaselineView | None = None
    #: What the accept-blueprint dialog states before it writes (AC10).
    baseline_preview: BaselinePreview | None = None
    #: Whether the work is finished on main, apart from what the ticket states say.
    done_ledger: DoneLedgerView = DoneLedgerView()
    #: Whether the triage thread wakes itself on a stall, and how its last wake went.
    drive: DriveView = DriveView()
    #: Which loops keep forcing a person to step in, and who owns the fix.
    #: Always present — empty groups and a zero total when nothing is filed —
    #: because the client treats it as a required field.
    friction: FrictionRollUp = FrictionRollUp()
    #: What this initiative completed that turned out to be WRONG, paired with
    #: the effort counts above it. REQUIRED and undefaulted, which is what makes
    #: "every effort count travels with an outcome signal" structural rather
    #: than a convention: if this were nullable or defaulted, the friction count
    #: would still be on the payload and a transport could return it with the
    #: outcome absent — exactly the pairing the criterion forbids.
    outcome: OutcomeRollUp
    generated_at: datetime


class InitiativePlanUpdate(BaseModel):
    """An operator's direct edit. Omitted fields are left as they are."""

    mode: ScheduleMode | None = None
    notes: str | None = None
    targets: list[ScheduleTargetInput] = []


class ScheduleProposalCreate(BaseModel):
    """What the planner submits. Items may name the initiative or its milestones."""

    rationale: str
    items: list[ScheduleTargetInput]
    mode: ScheduleMode | None = None


class PlanNodeView(BaseModel):
    """One ticket in the plan's dependency graph."""

    id: str
    external_id: str
    title: str
    workspace_slug: str
    state: TicketState
    status: NodeStatus
    lane: str
    #: Its milestone; null for a prerequisite outside the initiative.
    milestone_id: str | None
    #: Dependency depth among open work: 1 means nothing open before it.
    step: int
    deps: list[str]
    #: Prerequisites not yet done.
    waiting_on: list[str]
    start: datetime | None
    finish: datetime | None
    duration_days: float | None
    basis: ForecastBasis
    assumed: bool
    critical: bool
    external: bool


class AutopilotEventView(BaseModel):
    action: AutopilotAction
    ticket_id: str | None
    ticket_external_id: str | None
    detail: str
    created_at: datetime


class AutopilotView(BaseModel):
    enabled: bool
    max_parallel: int
    #: Why it stopped itself; blank when it has not.
    paused_reason: str
    #: Plan tickets holding a lane right now (running, queued, or awaiting approval).
    in_flight: int
    #: Ready tickets it would start next, in the order it would start them.
    next_up: list[str]
    #: False on a sandbox server, where the loop never runs.
    available: bool
    recent: list[AutopilotEventView]
    #: What ends a run on its own (`autopilot_timing`); empty runs until turned off.
    stops: list[AutopilotStop] = Field(default_factory=list)
    schedule: AutopilotSchedule = Field(default_factory=AutopilotSchedule)
    #: While on: the earliest instant a time stop or its scheduled window ends it.
    stops_at: datetime | None = None
    #: While off: the next instant its schedule turns it on.
    next_start: datetime | None = None


class AutopilotUpdate(BaseModel):
    """Omitted fields are left as they are. `stops=[]` clears the stops, and an
    empty `schedule` clears the schedule."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    enabled: bool | None = None
    """On queues ready tickets now and every minute; off finishes what is running, then stops."""
    max_parallel: int | None = Field(default=None, ge=1, le=12)
    """How many of its tickets may run at once (1-12). Only the operator sets more than 1: an agent may set 1, and an agent turning it on runs it at 1."""
    stops: list[AutopilotStop] | None = None
    schedule: AutopilotSchedule | None = None


class SubtreeAutopilotView(BaseModel):
    """The autopilot of a plan rooted at a milestone or parent ticket.

    The initiative page reads `AutopilotView` beside the whole plan graph; a
    parent's card has no graph to look ids up in, so the tickets come resolved.
    """

    root_id: str
    autopilot: AutopilotView
    #: Work items under the parent the autopilot plans over, and how many are open.
    total_items: int
    open_items: int
    next_up: list[AutopilotTicketRef]
    waiting_on_person: list[AutopilotTicketRef]
    blocked: list[AutopilotTicketRef]
    #: The parent itself, or an ancestor, with its own orchestration running:
    #: that run works through these items, so the autopilot waits for it.
    running_above: AutopilotTicketRef | None
    #: Initiatives and parents above this one whose autopilot is on, and so
    #: already starts work here; each one's cap holds.
    also_driven_by: list[AutopilotTicketRef]


__all__ = [
    "AppetiteSet",
    "AppetiteState",
    "AppetiteView",
    "BaselinePiece",
    "BaselinePreview",
    "BaselineView",
    "FrictionEvidenceList",
    "FrictionEvidenceRecord",
    "FrictionGroup",
    "FrictionIncompleteRow",
    "FrictionLoopRow",
    "FrictionRollUp",
    "InitiativeCyclesView",
    "InitiativeMilestoneView",
    "InitiativeProgress",
    "InitiativeView",
    "WorkspacePace",
    "MilestoneSchedule",
    "ScheduleTargetInput",
    "ScheduleProposalView",
    "InitiativePlanView",
    "InitiativePlanUpdate",
    "ScheduleProposalCreate",
    "PlanNodeView",
    "AutopilotEventView",
    "AutopilotView",
    "AutopilotUpdate",
    "AutopilotTicketRef",
    "SubtreeAutopilotView",
]
