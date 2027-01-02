"""Filing a ticket and editing one, as operations.

These were written twice, as MCP tools (`loregarden_create_ticket`,
`loregarden_update_ticket`, `loregarden_set_ticket_workflow`) and as
`POST /api/tickets` and `PATCH /api/tickets/{id}`, and the two had drifted:

- the routes found a ticket (and a parent) by UUID alone, where the tools took
  an external id too;
- a PATCH carrying ``stage_status`` with no ``stage_key`` answered 200 and set
  nothing, where the tool refused it.

Each operation now holds the one behaviour. What stays a transport's own is
what its callers were promised: an agent's filing on a supervised run is
budgeted, placed and recorded (`caller.orchestrated`); an agent's edit that
changes nothing is refused, where the page's PATCH of nothing has always
answered with the ticket; and each transport is answered in its own shape.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from loregarden.models.domain import (
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkItemType,
    WorkKind,
)
from loregarden.models.domain.wait_tables import ParkWait, WaitKind
from loregarden.services.acceptance_criteria import CRITERIA_MODES, load_criteria, merge_criteria
from loregarden.services.agent_ticket_filing import (
    check_filing_budget,
    filing_run,
    place_finding,
    record_filing,
)
from loregarden.services.criterion_ids import ids_for_normalized
from loregarden.services.discovered_work import record_discovery
from loregarden.services.finding_intake import Filing, intake_filing
from loregarden.services.finding_triage import place_in_triage, refuse_agent_reparent
from loregarden.services.initiative_appetite import (
    appetite_for_new_initiative,
    refuse_appetite_on_non_initiative,
    refuse_appetite_out_of_range,
)
from loregarden.services.intervention_guard import (
    BlockSnapshot,
    guard_cleared_block,
    snapshot_block,
)
from loregarden.services.operations.advertised import one_of, one_of_values
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.piece_model import ESTIMATE_BOUNDS, PIECE_FIELD_NAMES, parse_kind
from loregarden.services.tickets.ticket_dependencies import resolve_prerequisites
from loregarden.services.tickets.ticket_detail_view import ticket_detail
from loregarden.services.tickets.ticket_revision_guard import guard_ticket_revision
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_state_payload import ticket_state_payload
from loregarden.services.tickets.ticket_tags import normalize_tags
from loregarden.services.tickets.ticket_waits import park_wait, parse_wait_kind
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

#: MCP callers have always been able to send keys a tool does not read.
_LENIENT = ConfigDict(extra="ignore", use_attribute_docstrings=True)


# --- filing a ticket -------------------------------------------------------------------


class TicketCreateArgs(BaseModel):
    """A new ticket. MCP names its parent ``parent``; REST's ``parent_ticket_id``
    arrives here too. Either is a UUID or an external id."""

    model_config = _LENIENT

    workspace_slug: str = ""
    """Workspace slug, e.g. loregarden. Omit for an initiative, which spans workspaces; required
    for every other type.
    """
    title: str = ""
    """Ticket title."""
    work_item_type: str = Field(
        default=WorkItemType.TASK.value, json_schema_extra=one_of(WorkItemType)
    )
    """Work item type (default task)."""
    parent: str = ""
    """Parent ticket, as a UUID or external id — resolved the same way loregarden_get_ticket
    resolves ticket_id.
    """
    description: str = ""
    """Ticket description (default empty)."""
    acceptance_criteria: list[str] = []
    """Acceptance criteria, one per entry: each one behaviour that shows the work is done. At least
    one is required, except for a milestone, an initiative or a conceptual ticket.
    """
    priority: int = 3
    """Priority 1-3 (default 3)."""
    #: The page's field; MCP's schema has never offered it.
    milestone: str = ""
    external_id: str = ""
    """Explicit external id; spelled from workspace, milestone and number when empty."""
    #: Prerequisites it waits for, as UUIDs or external ids.
    depends_on: list[str] = []
    """Tickets this one waits for, as UUIDs or external ids. Name them here, not only in the
    description: nothing dispatches a ticket until these are done and landed. Cannot be this
    ticket's parent or any ancestor — a parent is done only when its children are.
    """
    kind: str | None = Field(default=None, json_schema_extra=one_of(WorkKind))
    """What the work is for, independent of its type. Default: fix for a bug, else build."""
    is_conceptual: bool = False
    """An unknown region carrying an estimate range and a risk record, with no runnable work yet.
    Requires estimate_low_cycles, estimate_high_cycles, risk_cause, risk_effect and risk_impact.
    """
    estimate_low_cycles: int | None = None
    """Low end of the estimate range, in whole cycles (0 or more). Set both bounds or neither."""
    estimate_high_cycles: int | None = None
    """High end of the estimate range, in whole cycles; not below the low end."""
    risk_cause: str = ""
    """Risk record: what could go wrong (required when conceptual)."""
    risk_effect: str = ""
    """Risk record: what that does (required when conceptual)."""
    risk_impact: str = ""
    """Risk record: what it costs (required when conceptual)."""
    is_integration_point: bool = False
    """Descendants' work lands on this ticket's branch; its whole subtree must share one
    workspace.
    """
    is_theme: bool = False
    """A standing Inventory area: never completes and never holds a blueprint."""
    appetite_cycles: int | None = None
    """Cycles this INITIATIVE is willing to spend, written as its appetite version 1.
    An initiative carries its appetite from the moment it is established, before any
    blueprint is shaped to it; this is how that is reachable in the same call. Refused
    on any other work_item_type. 1 or more.
    """
    distinct_from: list[str] = []
    """For a pipeline agent's finding: the open tickets the filing was refused as reading like,
    when this is a different defect. Name every one the refusal listed. The same defect is
    recorded on that ticket with loregarden_record_occurrence instead.
    """
    distinct_reason: str = ""
    """With distinct_from: how this defect differs from the tickets it names."""
    split_from_scope: str = ""
    """For the role writing the scope of the ticket you are on (scoper, planner, spec,
    ui-design), when that ticket cannot hold all of it (its criteria are at the cap, or it
    is too broad for one pass): which of its scope this ticket carries. It is filed beside
    that ticket and decided follow_up at once, so their parent waits for it. Leave empty
    for a finding.
    """
    observation: str = ""
    """Required for a pipeline agent's finding (not for split_from_scope): what shows the defect
    is live, such as a run id, a row id, a PR, or a log line, or exactly 'reasoned, not
    observed' if you reasoned it from code. A reasoned finding is filed in the workspace's
    'Findings to triage' milestone, not beside your ticket, and only a person moves it into a
    milestone.
    """


@dataclass(frozen=True)
class FiledTicket:
    ticket: Ticket
    #: Where a supervised run's filing was moved to, when it was ("" when not).
    placed: str = ""
    #: For a run's finding: the files it names that its source ticket's runs changed.
    own_work_paths: tuple[str, ...] = ()


def _work_item_type(raw: str) -> WorkItemType:
    try:
        return WorkItemType(raw or WorkItemType.TASK.value)
    except ValueError as exc:
        raise ValueError(f"Unknown work_item_type: {raw}") from exc


def _parent_id(session: Session, parent: str) -> str | None:
    """The parent's UUID. Not workspace-scoped here: `TicketService.create_ticket`
    already refuses a parent from another workspace, and scoping twice would only
    risk the two checks disagreeing."""
    ref = parent.strip()
    if not ref:
        return None
    try:
        return OrchestrationCallbackService(session).resolve_ticket(ticket_id=ref).id
    except ValueError as exc:
        raise ValueError(f"Parent ticket not found: {ref}") from exc


def _prerequisites(session: Session, refs: list[str]) -> list[Ticket]:
    try:
        return resolve_prerequisites(session, refs)
    except ValueError as exc:
        # The type is kept (a missing one is still a 404 on REST); the message
        # says which list the reference came from.
        exc.args = (f"Prerequisite: {exc}",)
        raise


def _create(session: Session, args: TicketCreateArgs, caller: Caller) -> FiledTicket:
    work_item_type = _work_item_type(args.work_item_type)
    # Before anything is filed: a 400 raised after the row exists leaves a
    # ticket behind that the caller was told failed.
    refuse_appetite_on_non_initiative(work_item_type, args.appetite_cycles)
    # The value, checked at the same point as the type: `set_appetite` runs
    # after `create_ticket` has committed, so an out-of-range value refused
    # there leaves the initiative and the pool number it consumed behind.
    refuse_appetite_out_of_range(args.appetite_cycles)
    parent_ticket_id = _parent_id(session, args.parent)
    prerequisites = _prerequisites(session, args.depends_on)

    # A supervised run's filing is a finding: budgeted, placed beside its source,
    # and recorded with the ticket, so neither exists without the other.
    run = filing_run(session, caller.run_id) if caller.orchestrated else None
    placed = ""
    on_insert = None
    intake = None
    if run is not None:
        check_filing_budget(session, run)
        intake = intake_filing(
            session,
            run,
            Filing(
                workspace_slug=args.workspace_slug,
                title=args.title,
                description=args.description,
                distinct_from=args.distinct_from,
                distinct_reason=args.distinct_reason,
                split_from_scope=args.split_from_scope,
                observation=args.observation,
            ),
        )
        on_insert = partial(record_discovery, session, run, intake=intake)
        placement = (
            place_in_triage(session, args.workspace_slug, work_item_type)
            if intake.observed is False
            else place_finding(session, run, parent_ticket_id, work_item_type)
        )
        parent_ticket_id, work_item_type, placed = (
            placement.parent_ticket_id,
            placement.work_item_type,
            placement.moved,
        )

    ticket = TicketService(session).create_ticket(
        workspace_slug=args.workspace_slug,
        title=args.title,
        work_item_type=work_item_type,
        parent_ticket_id=parent_ticket_id,
        description=args.description,
        acceptance_criteria=args.acceptance_criteria,
        priority=args.priority,
        milestone=args.milestone,
        external_id=args.external_id,
        depends_on=prerequisites,
        created_by="agent" if run is not None else "user",
        on_insert=on_insert,
        **args.model_dump(include=set(PIECE_FIELD_NAMES)),
    )
    appetite_for_new_initiative(session, ticket.id, args.appetite_cycles)
    if run is not None:
        record_filing(session, run, ticket)
    return FiledTicket(
        ticket=ticket,
        placed=placed,
        own_work_paths=tuple(intake.own_work_paths) if intake else (),
    )


def _filed_reply(_session: Session, filed: FiledTicket) -> dict[str, Any]:
    ticket = filed.ticket
    return {
        "id": ticket.id,
        "external_id": ticket.external_id,
        # Echoed back so a caller that supplied an id of its own can see where it
        # landed, rather than reading `external_id` and finding a different string.
        "legacy_external_id": ticket.legacy_external_id,
        "title": ticket.title,
        **({"placed": filed.placed} if filed.placed else {}),
        **(
            {
                "own_work_paths": list(filed.own_work_paths),
                "own_work": (
                    "This names files the ticket you are working on changed: it is that "
                    "ticket's own work, and its spec will be asked to amend it."
                ),
            }
            if filed.own_work_paths
            else {}
        ),
    }


def _filed_detail(session: Session, filed: FiledTicket) -> Any:
    return ticket_detail(session, filed.ticket)


# --- editing a ticket ------------------------------------------------------------------


class TicketUpdateArgs(BaseModel):
    """An edit to one ticket. ``None`` is "not supplied" throughout.

    The union of both transports' fields: MCP's schema offers the content
    fields, ``mode`` and ``parent``; the page's PATCH model offers the content
    fields and the panel's (branch, stages, checks, overrides). Each transport's
    own model keeps the other's fields out.
    """

    model_config = _LENIENT

    ticket_id: str
    """Loregarden ticket UUID or external id."""
    state: str | None = Field(default=None, json_schema_extra=one_of(TicketState))
    """New ticket state. 'parked' means a person owes this work and the rest of the subtree should
    carry on without it; 'blocked' means the run stopped and someone should look, and holds the
    parent up.
    """
    auto_state: bool | None = None
    """Whether the workflow may recompute this ticket's state. Naming a 'state' pins it, and
    nothing unpins it on its own — a pinned ticket is skipped by the workflow's own derivation, by
    the parent rollup, and by queue repair, so it can resolve every stage and never settle. Send
    true to release the pin (on its own, or beside a state that is where the ticket waits rather
    than where it ends up); false pins it without naming a new state.
    """
    wait_reason: str | None = None
    """What the ticket is waiting for, in a sentence. Required with state 'parked'; on a ticket
    already parked, sent alone, it replaces the wait.
    """
    wake_at: str | None = None
    """With wait_reason: the day to look at it again, as an ISO date (2027-01-18, start of that
    day UTC) or date-time. Still ahead, or refused. Makes the wait a date wait.
    """
    waits_for: str | None = None
    """With wait_reason: the ticket it is waiting for (UUID or external id). Makes the wait a
    ticket wait.
    """
    waits_for_pr: str | None = None
    """With wait_reason: the pull request it is waiting for, in any GitHub repository: its URL,
    'owner/repo#91', or 'owner/repo@branch' when it is not open yet. Loregarden checks it, and
    resumes the ticket when it merges. Makes the wait an external wait.
    """
    wait_kind: str | None = Field(default=None, json_schema_extra=one_of(WaitKind))
    """With wait_reason: what it waits for. Defaults from what you give: 'date' with wake_at,
    'ticket' with waits_for, 'external' with waits_for_pr, else 'person'. 'external' is something
    outside loregarden.
    """
    title: str | None = None
    """New ticket title."""
    description: str | None = None
    """New ticket description (replaces the existing one)."""
    acceptance_criteria: list[str] | None = None
    """Acceptance criteria, one per entry. Combined with the stored list per 'mode'. Send [] with
    mode 'replace' to clear them.
    """
    acceptance_criterion_ids: list[str] | None = None
    """The id each entry of acceptance_criteria was read with (from the ticket's
    acceptance_criterion_ids), in the same order; "" for a new criterion. Send them when you
    reword a criterion, so it keeps its id and any proof of the old wording shows as stale.
    Only with mode 'replace'.
    """
    #: How ``acceptance_criteria`` combines with the stored list.
    mode: str | None = Field(default=None, json_schema_extra=one_of_values(CRITERIA_MODES))
    """How acceptance_criteria combines with the stored list. 'replace' (default) overwrites it;
    'append' adds entries not already present. Read the ticket first if you mean to replace.
    """
    out_of_scope: list[str] | None = None
    """What the spec rules out of this ticket's scope, one entry each, written as '<what> — <why>'.
    Replaces the stored list; read the ticket first. Reviewers check findings against it.
    """
    no_diff_reason: str | None = None
    """Why this ticket's own branch changes nothing by design: its deliverable is control-plane
    state in this repository (an artifact revision, a ticket edit, a workflow-template change),
    or it lands in another repository. Say which. Set, the verify and review stages run without
    a diff instead of blocking on an empty branch, and their agents read this reason, judging it
    against the criteria ledger. Send "" to clear it.
    """
    tags: list[str] | None = None
    """Free-form labels. Replaces the stored tags outright — read the ticket first and resend the
    ones to keep. Send [] to clear them.
    """
    priority: int | None = None
    """New priority, 1-3 (1 is highest)."""
    #: UUID or external id; "" detaches (legal only for a milestone).
    parent: str | None = None
    """Move this work item under a different parent, by UUID or external id. Use it to lift a
    human-gated ticket off a critical path.
    """
    #: The revision the caller's draft was seeded from; refused if the row moved.
    expected_revision: int | None = None
    """The ticket's 'revision' as you last read it, to have this edit refused if somebody else
    wrote the ticket in the meantime. The refusal is a revision_conflict carrying the current
    revision, and nothing is written. Omit it for today's behaviour, which is last-write-wins: a
    successful update returns the new revision, so a run of consecutive edits can carry the
    previous reply forward.
    """
    # The page's panel.
    checked_acceptance_criteria: list[str] | None = None
    branch: str | None = None
    workflow_stage_key: str | None = None
    workflow_stage_status: StageStatus | None = None
    workflow_template_slug: str | None = None
    stage_key: str | None = None
    stage_status: StageStatus | None = None
    stage_updates: dict[str, StageStatus] | None = None
    compatibility_posture: str | None = None
    git_automation: dict[str, bool | int | str] | None = None
    kind: str | None = Field(default=None, json_schema_extra=one_of(WorkKind))
    """New kind: what the work is for, independent of its type."""
    # `is_conceptual` is NOT here. Clearing it is the recorded "resolved" moment and
    # earns a validation reference, a baseline and an event, so it belongs to
    # `OperationId.PIECE_CONCEPTUAL_SET` (`operations/conceptual.py`) alone; a patch
    # naming it is refused by `UpdateTicketRequest`'s forbidden extras.
    estimate_low_cycles: int | None = None
    """New low end of the estimate range, in whole cycles. Both bounds stay set or both null."""
    estimate_high_cycles: int | None = None
    """New high end of the estimate range, in whole cycles; not below the low end."""
    risk_cause: str | None = None
    """New risk cause."""
    risk_effect: str | None = None
    """New risk effect."""
    risk_impact: str | None = None
    """New risk impact."""
    is_integration_point: bool | None = None
    """Whether descendants' work lands on this ticket's branch; refused if its subtree already
    spans workspaces.
    """
    is_theme: bool | None = None
    """Whether this is a standing Inventory area."""


#: Fields that reach `UpdateTicketRequest` as they arrive.
_AS_SENT = frozenset(
    {
        "auto_state",
        "title",
        "description",
        "out_of_scope",
        "no_diff_reason",
        "checked_acceptance_criteria",
        "branch",
        "workflow_stage_key",
        "workflow_stage_status",
        "workflow_template_slug",
        "stage_key",
        "stage_status",
        "stage_updates",
        "compatibility_posture",
        "git_automation",
        "estimate_low_cycles",
        "estimate_high_cycles",
        "risk_cause",
        "risk_effect",
        "risk_impact",
        "is_integration_point",
        "is_theme",
    }
)


def refuse_unpaired_stage_status(stage_key: str | None, stage_status: object) -> None:
    """A status names no stage on its own; setting it on whichever stage is
    current would assert an outcome nobody chose."""
    if stage_status and not (stage_key or "").strip():
        raise ValueError("stage_status was given without stage_key.")


def _criteria_fields(ticket: Ticket, args: TicketUpdateArgs) -> dict[str, Any]:
    """The acceptance-criteria half of an edit: the list and its ``mode``.

    `mode` is meaningless without the criteria it combines, so naming it alone
    is refused rather than ignored.
    """
    mode = args.mode or "replace"
    if mode not in CRITERIA_MODES:
        raise ValueError(f"mode must be one of {', '.join(CRITERIA_MODES)} (got {mode!r})")
    if args.acceptance_criteria is None:
        if args.mode is not None:
            raise ValueError("mode was given without acceptance_criteria")
        if args.acceptance_criterion_ids is not None:
            raise ValueError("acceptance_criterion_ids was given without acceptance_criteria")
        return {}
    fields: dict[str, Any] = {
        "acceptance_criteria": merge_criteria(
            load_criteria(ticket.acceptance_criteria_json), args.acceptance_criteria, mode
        )
    }
    if args.acceptance_criterion_ids is not None:
        if mode != "replace":
            raise ValueError("acceptance_criterion_ids goes only with mode 'replace'")
        fields["acceptance_criterion_ids"] = ids_for_normalized(
            args.acceptance_criteria, args.acceptance_criterion_ids
        )
    return fields


def collect_update_fields(ticket: Ticket, args: TicketUpdateArgs) -> dict[str, Any]:
    """The `UpdateTicketRequest` fields an edit names, validated.

    Excludes ``parent``, which needs a resolver, and ``expected_revision``,
    which is an edge concern and must never make an empty edit look like one.
    """
    refuse_unpaired_stage_status(args.stage_key, args.stage_status)
    fields = args.model_dump(include=_AS_SENT, exclude_none=True)
    # A bound sent as null is a clear, not "not supplied": it must reach the
    # applier so the range is judged on the state it leaves.
    fields.update(args.model_dump(include=set(ESTIMATE_BOUNDS) & args.model_fields_set))
    if args.stage_key and args.stage_status is None and args.workflow_stage_key is None:
        # A stage with no status moves the cursor to it, as `set_ticket_workflow`
        # does; `update_ticket_manual` would otherwise drop the key and answer 200.
        del fields["stage_key"]
        fields["workflow_stage_key"] = args.stage_key.strip()
    if args.state is not None:
        fields["state"] = TicketState(args.state)
    if args.kind is not None:
        fields["kind"] = parse_kind(args.kind)
    fields.update(_criteria_fields(ticket, args))
    if args.tags is not None:
        fields["tags"] = normalize_tags(args.tags)
    if args.priority is not None:
        if args.priority < 1 or args.priority > 3:
            raise ValueError(f"Invalid priority {args.priority}: must be in [1, 3]")
        fields["priority"] = args.priority
    return fields


def _guard_if_unblocked(
    session: Session, ticket: Ticket, blocked: BlockSnapshot | None, caller: Caller
) -> None:
    """A person moved the ticket out of its block, so its cause ends in its guard.

    A person is a caller outside a supervised run: the page's manual update, or
    the operator's own session.
    """
    if blocked is not None and ticket.state is not TicketState.BLOCKED and not caller.orchestrated:
        guard_cleared_block(session, ticket, blocked)


def _requested_wait(
    resolver: OrchestrationCallbackService, ticket: Ticket, args: TicketUpdateArgs
) -> ParkWait | None:
    """The wait an edit names, validated; None when it names none.

    Any wait field without a reason is refused by `park_wait`, so a wake date
    sent alone is an error rather than silently dropped.
    """
    named = (args.wait_reason, args.wake_at, args.waits_for, args.waits_for_pr, args.wait_kind)
    if all(value is None for value in named):
        return None
    target = (args.waits_for or "").strip()
    kind = (args.wait_kind or "").strip()
    return park_wait(
        reason=args.wait_reason,
        kind=parse_wait_kind(kind) if kind else None,
        wake_at=args.wake_at,
        waits_for_ticket_id=resolver.resolve_ticket(ticket_id=target).id if target else None,
        waits_for_pr=args.waits_for_pr,
        parking_ticket_id=ticket.id,
    )


def _update(session: Session, args: TicketUpdateArgs, caller: Caller) -> Ticket:
    resolver = OrchestrationCallbackService(session)
    ticket = resolver.resolve_ticket(ticket_id=args.ticket_id)
    fields = collect_update_fields(ticket, args)
    wait = _requested_wait(resolver, ticket, args)
    if wait is not None:
        fields["wait"] = wait
    if args.parent is not None:
        # "" is a deliberate detach, so it must reach the applier, not be
        # dropped as falsy.
        parent = args.parent.strip()
        fields["parent_ticket_id"] = resolver.resolve_ticket(ticket_id=parent).id if parent else ""
        if caller.orchestrated:
            refuse_agent_reparent(session, ticket, fields["parent_ticket_id"])
    if not fields and caller.transport is not Transport.REST:
        # An agent told "done" for a call that changed nothing is the failure
        # this refusal exists for. The page's empty PATCH answers with the
        # ticket, as it always has.
        raise ValueError(
            "Nothing to update — supply at least one of: state, auto_state, wait_reason, "
            "title, description, priority, acceptance_criteria, out_of_scope, no_diff_reason, "
            "tags, parent."
        )
    # After the fields guard, so a refused call does not claim the row. Not in
    # `update_ticket_manual`: its system writers must never fail on contention.
    if args.expected_revision is not None:
        guard_ticket_revision(
            session, ticket_id=ticket.id, expected_revision=args.expected_revision
        )
    blocked = snapshot_block(ticket)
    OrchestrationService(session).update_ticket_manual(ticket, UpdateTicketRequest(**fields))
    _guard_if_unblocked(session, ticket, blocked, caller)
    return ticket


class TicketWorkflowArgs(BaseModel):
    """Put a ticket on a workflow, or move it to a stage (with a status, or not)."""

    model_config = _LENIENT

    ticket_id: str
    """Loregarden ticket UUID or external id."""
    #: "" takes the ticket off its workflow.
    workflow_template_slug: str | None = None
    """Workflow template slug to assign. Empty string removes the workflow."""
    stage_key: str | None = None
    """Stage to move the ticket to. Alone, it just becomes the current stage and keeps whatever
    status it already had — moving the cursor does not mark the target complete. Pass stage_status
    to set one.
    """
    stage_status: str | None = Field(default=None, json_schema_extra=one_of(StageStatus))
    """Status to set on stage_key. Requires stage_key. Naming 'done' here asserts that stage
    finished, so use it to restore a real outcome, not to move the cursor.
    """


def _set_workflow(session: Session, args: TicketWorkflowArgs, caller: Caller) -> Ticket:
    """Both halves go through `update_ticket_manual`, so a stage reset gets the
    retry-budget refresh and state reconciliation the panel's own edit gets."""
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    fields: dict[str, Any] = {}
    if args.workflow_template_slug is not None:
        fields["workflow_template_slug"] = args.workflow_template_slug

    stage_key = (args.stage_key or "").strip()
    stage_status = (args.stage_status or "").strip()
    refuse_unpaired_stage_status(stage_key, stage_status)
    if stage_key and stage_status:
        fields["stage_key"] = stage_key
        fields["stage_status"] = StageStatus(stage_status)
    elif stage_key:
        # Alone, a stage key moves the cursor and keeps the stage's status.
        fields["workflow_stage_key"] = stage_key

    if not fields:
        raise ValueError("Nothing to change — supply workflow_template_slug, stage_key, or both.")
    blocked = snapshot_block(ticket)
    OrchestrationService(session).update_ticket_manual(ticket, UpdateTicketRequest(**fields))
    _guard_if_unblocked(session, ticket, blocked, caller)
    return ticket


def _state_reply(session: Session, ticket: Ticket) -> dict[str, Any]:
    return ticket_state_payload(session, ticket.id)


def _detail_reply(session: Session, ticket: Ticket) -> Any:
    session.refresh(ticket)
    return ticket_detail(session, ticket)


#: An agent's reply is the state payload every MCP write returns; the page's is
#: the detail it renders.
_EDIT_REPLIES: Mapping[Transport, Callable[[Session, Any], Any]] = {
    Transport.MCP: _state_reply,
    Transport.CLI: _state_reply,
    Transport.REST: _detail_reply,
}

TICKET_WRITES = (
    Operation(
        id=OperationId.TICKET_CREATE,
        effect=Effect.WRITE,
        args=TicketCreateArgs,
        handler=_create,
        replies={
            Transport.MCP: _filed_reply,
            Transport.CLI: _filed_reply,
            Transport.REST: _filed_detail,
        },
    ),
    Operation(
        id=OperationId.TICKET_UPDATE,
        effect=Effect.WRITE,
        args=TicketUpdateArgs,
        handler=_update,
        replies=_EDIT_REPLIES,
    ),
    Operation(
        id=OperationId.TICKET_WORKFLOW_SET,
        effect=Effect.WRITE,
        args=TicketWorkflowArgs,
        handler=_set_workflow,
        replies={Transport.MCP: _state_reply, Transport.CLI: _state_reply},
        unavailable_on={
            Transport.REST: "no route of its own: the page sets the same fields through "
            "PATCH /api/tickets/{id} (ticket_update), with the same stage pairing check",
        },
    ),
)
