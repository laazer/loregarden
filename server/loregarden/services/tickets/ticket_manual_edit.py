"""Applying a human's (or an agent's) direct edits to a ticket.

Split out of `services.orchestration`, which had reached its 1500-line cap. The
cluster is a single concern — everything reachable from the PATCH endpoint and
`loregarden_update_ticket` — and it was also the part of that module growing
fastest, so it is the right piece to move rather than the most convenient one.

These are free functions taking the `OrchestrationService` rather than methods,
because the service is what owns the session and the workflow helpers they need
(`_resolve_stages`, `_reconcile_workflow`, `refresh_stage_retry_budget`). The
service keeps a thin `update_ticket_manual` delegate so every existing caller —
`api/tickets.py`, `mcp/ticket_ops_tools.py`, `mcp/ticket_edit_tools.py` — is
unchanged.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from loregarden.core.event_bus import EventType, event_bus
from loregarden.models.domain import (
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import stage_state
from loregarden.services.acceptance_criteria import (
    guard_criteria_growth,
    load_checked,
    load_criteria,
    normalize_criteria,
    serialize_checked,
    serialize_criteria,
)
from loregarden.services.compatibility_posture import apply_compatibility_posture
from loregarden.services.criterion_ids import carry_ids
from loregarden.services.git.git_automation_config import serialize_override
from loregarden.services.hierarchy_service import reparent_ticket
from loregarden.services.piece_model import PIECE_FIELD_NAMES, piece_fields_of, resolve_piece_edit
from loregarden.services.stages.stage_liveness import refuse_unrun_running
from loregarden.services.tickets.ticket_growth_guard import guard_description_growth
from loregarden.services.tickets.ticket_rollup import reconcile_ancestors, reconcile_lineage
from loregarden.services.tickets.ticket_state_service import WaitRequired, choose
from loregarden.services.tickets.ticket_tags import serialize_tags
from loregarden.services.tickets.ticket_waits import replace_wait
from loregarden.services.unasked_awaits import refuse_unasked_awaits
from loregarden.services.workflow_service import WorkflowService
from loregarden.services.workflow_state import (
    parse_stage_map,
    parse_stage_notes,
    serialize_stage_map,
    set_stage_status,
)
from loregarden.services.worktree_lifecycle import ReleaseAnswer, release_ticket_worktree

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)


def _content_fields(ticket: Ticket) -> tuple[str, str, str, str, str, str]:
    """The stored form of every field a content edit can touch.

    Snapshotting once before and once after is what lets each field below be a
    plain assignment: no per-field compare-then-flag, and no way to add a field
    to the edit path but forget to make it bump the revision.
    """
    return (
        ticket.title,
        ticket.description,
        ticket.acceptance_criteria_json,
        ticket.out_of_scope_json,
        ticket.no_diff_reason,
        ticket.tags_json,
    )


CRITERIA_FROZEN_MESSAGE = (
    "Acceptance criteria are frozen on a done ticket: they are the record of what "
    "was delivered. Reopen the ticket to change what it asks for. To add follow-up "
    "work now, file a sibling under the same parent with loregarden_create_ticket "
    "and depends_on set to this ticket."
)


def _criteria_frozen(ticket: Ticket, body: UpdateTicketRequest) -> bool:
    """Whether this request leaves the ticket done, so its criteria may not change.

    A request that also moves the ticket out of done is a reopen, and a reopened
    ticket's requirement is open for editing again.
    """
    return ticket.state == TicketState.DONE and body.state in (None, TicketState.DONE)


def _guard_frozen_criteria(ticket: Ticket, body: UpdateTicketRequest) -> None:
    """Refuse a change to a done ticket's criteria or their checks.

    Compared rather than refused on presence: the edit form sends every field
    back on save, so an unchanged list must still pass.
    """
    if not _criteria_frozen(ticket, body):
        return
    criteria = load_criteria(ticket.acceptance_criteria_json)
    if (
        body.acceptance_criteria is not None
        and load_criteria(serialize_criteria(body.acceptance_criteria)) != criteria
    ):
        raise ValueError(CRITERIA_FROZEN_MESSAGE)
    if body.checked_acceptance_criteria is not None and set(
        load_checked(serialize_checked(body.checked_acceptance_criteria, criteria), criteria)
    ) != set(load_checked(ticket.checked_criteria_json, criteria)):
        raise ValueError(CRITERIA_FROZEN_MESSAGE)


def _apply_content_edits(ticket: Ticket, body: UpdateTicketRequest) -> bool:
    """The fields whose change earns a revision bump. Returns whether any did.

    **Guard, then mutate**, and the order is the fix rather than a tidying.
    Every refusal this edit can earn runs against the incoming body first, and
    nothing is assigned until all of them have passed: `ticket.description =
    body.description` used to run two statements *above* the criteria guard, so
    a refused criteria write had already mutated the ORM object, and whether
    that reached the row depended on who committed next.

    The guards stay in this function rather than in a `_guard_content_edits`
    helper on purpose: the ticket-content census
    (`test_ticket_size_guard.py::test_every_ticket_content_writer_is_a_guarded_seam_or_a_named_exception`)
    reads which guards the writing function itself calls, so a guard one frame
    away reads to it — and to a reviewer — as no guard at all.
    """
    _guard_frozen_criteria(ticket, body)

    title = body.title.strip() if body.title is not None else ""
    if body.title is not None and not title:
        raise ValueError("Title cannot be empty")

    if body.description is not None:
        guard_description_growth(ticket.description, body.description)

    if body.acceptance_criteria is not None:
        guard_criteria_growth(
            load_criteria(ticket.acceptance_criteria_json), body.acceptance_criteria
        )
    carried = _carried_ids(body)

    before = _content_fields(ticket)

    if body.title is not None:
        ticket.title = title

    if body.description is not None:
        ticket.description = body.description

    if body.acceptance_criteria is not None:
        ticket.acceptance_criteria_json = serialize_criteria(body.acceptance_criteria)
        carry_ids(ticket, carried)

    if body.out_of_scope is not None:
        # Same shape as the criteria, so the same normalizer.
        ticket.out_of_scope_json = serialize_criteria(body.out_of_scope)

    if body.no_diff_reason is not None:
        ticket.no_diff_reason = body.no_diff_reason.strip()

    if body.tags is not None:
        ticket.tags_json = serialize_tags(body.tags)

    return _content_fields(ticket) != before


def _carried_ids(body: UpdateTicketRequest) -> list[str | None]:
    """The ids the edit vouches for, checked against the criteria it sends; []
    when it sends none, which vouches for nothing (each unchanged text keeps its id).

    Aligned to the list as normalized (`collect_update_fields` pairs an
    editor's raw rows), so here the counts must simply agree.
    """
    if body.acceptance_criterion_ids is None:
        return []
    if body.acceptance_criteria is None:
        raise ValueError("acceptance_criterion_ids was given without acceptance_criteria")
    criteria = normalize_criteria(body.acceptance_criteria)
    if len(body.acceptance_criterion_ids) != len(criteria):
        raise ValueError(
            f"acceptance_criterion_ids has {len(body.acceptance_criterion_ids)} entries for "
            f"{len(criteria)} acceptance criteria"
        )
    return list(body.acceptance_criterion_ids)


def _apply_criteria_checks(ticket: Ticket, body: UpdateTicketRequest) -> None:
    """Record which criteria are checked off, pruned to the criteria the ticket has.

    Runs after the content edit so a request that rewrites the criteria and the
    checks together is judged against the new list. Ticking a box is progress,
    not a change to what the ticket asks for, so it does not bump the revision.
    """
    criteria = load_criteria(ticket.acceptance_criteria_json)
    checked = (
        body.checked_acceptance_criteria
        if body.checked_acceptance_criteria is not None
        else load_checked(ticket.checked_criteria_json, criteria)
    )
    ticket.checked_criteria_json = serialize_checked(checked, criteria)


def _work_model_after(ticket: Ticket, body: UpdateTicketRequest) -> dict[str, Any] | None:
    """The work-model fields this edit leaves, refused unless whole; None when it names none.

    `exclude_unset`, so an estimate bound sent as None (a clear) is told from one not sent.
    """
    sent = body.model_dump(include=set(PIECE_FIELD_NAMES), exclude_unset=True)
    return resolve_piece_edit(ticket, sent) if sent else None


def _apply_work_model(ticket: Ticket, after: dict[str, Any] | None) -> bool:
    """Assign the validated work-model state; whether it changed a value.

    `is_conceptual` is not assigned here, and `UpdateTicketRequest` does not carry
    it: the flag's only writer is `conceptual_transitions.set_conceptual`, so this
    patch cannot resolve a piece without the evidence, the baseline or the event.
    The resolved state still *reads* the stored flag, so blanking a risk part on a
    conceptual piece is refused by `resolve_piece_edit` as before.
    """
    if after is None:
        return False
    before = piece_fields_of(ticket)
    ticket.kind = after["kind"]
    ticket.estimate_low_cycles = after["estimate_low_cycles"]
    ticket.estimate_high_cycles = after["estimate_high_cycles"]
    ticket.risk_cause = after["risk_cause"]
    ticket.risk_effect = after["risk_effect"]
    ticket.risk_impact = after["risk_impact"]
    ticket.is_integration_point = after["is_integration_point"]
    ticket.is_theme = after["is_theme"]
    return piece_fields_of(ticket) != before


def _apply_operator_edits(ticket: Ticket, body: UpdateTicketRequest) -> None:
    """Apply the fields a human edits directly (title, description, criteria, posture).

    Module-level rather than another branch inside update_ticket_manual, which is
    already well past its statement budget.
    """
    # Refused before anything is assigned, like the content guards.
    work_model = _work_model_after(ticket, body)
    content_updated = _apply_content_edits(ticket, body)
    content_updated |= _apply_work_model(ticket, work_model)
    _apply_criteria_checks(ticket, body)

    if body.priority is not None:
        if body.priority < 1 or body.priority > 3:
            raise ValueError("Priority must be between 1 and 3")
        if ticket.priority != body.priority:
            ticket.priority = body.priority
            content_updated = True

    if body.compatibility_posture is not None:
        apply_compatibility_posture(ticket, body.compatibility_posture)

    if body.git_automation is not None:
        # serialize_override drops unknown keys and stores "" for an empty
        # override, so {} means "inherit the workspace policy again".
        ticket.git_automation_json = serialize_override(body.git_automation)

    if content_updated:
        ticket.revision += 1
        ticket.last_updated_by = "human"


def _apply_workflow_template(
    orch: OrchestrationService, ticket: Ticket, body: UpdateTicketRequest
) -> None:
    """Attach, replace or clear the ticket's workflow template.

    An empty slug means "clear it", which is why the field is `str | None` and
    not just `str`: None is "leave it alone". Extracted so `update_ticket_manual`
    stays a flat list of the fields a caller may set.

    Imported at module level, unlike the copy this replaced: the function-local
    import existed only because `services.orchestration` and
    `services.workflow_service` could not import each other, and this module has
    no such cycle.
    """
    if body.workflow_template_slug is None:
        return
    wf = WorkflowService(orch.session)
    if not body.workflow_template_slug.strip():
        wf.clear_ticket_workflow(ticket)
    else:
        wf.set_ticket_workflow_template(ticket, body.workflow_template_slug)
    orch.session.refresh(ticket)


def _apply_state_edit(
    orch: OrchestrationService,
    ticket: Ticket,
    body: UpdateTicketRequest,
    *,
    delivered_elsewhere: str,
) -> None:
    """Set the ticket's state, and decide whether that choice is pinned.

    `state_locked` is how an operator says "I decided this", which stops
    `derive` recomputing it out from under them. Naming a state pins it;
    `auto_state=True` releases it; `wont_do` pins it hard, because abandoning is
    a statement about the ticket rather than a tally of its parts.
    """
    if body.auto_state is True:
        ticket.state_locked = False
    elif body.auto_state is False or body.state is not None:
        ticket.state_locked = True

    if _edit_wait_in_place(orch, ticket, body):
        return
    if body.state is None:
        return
    # The one writer that took any value from the API and wrote it unchecked.
    # `choose` validates it as a move somebody decided on.
    choose(
        orch.session,
        ticket,
        body.state,
        actor="human",
        emit=False,
        delivered_elsewhere=delivered_elsewhere,
        wait=body.wait,
    )
    if body.state == TicketState.WONT_DO:
        ticket.state_locked = True


def _refuse_stray_wait(ticket: Ticket, body: UpdateTicketRequest) -> None:
    """Refuse a wait that goes with neither a move to parked nor a ticket staying parked.

    Such a wait would be dropped while the edit answered as if it had been kept.
    A move to parked without one is refused here too, rather than by `choose`
    after the other fields have moved.
    """
    if body.state is TicketState.PARKED:
        if body.wait is None and ticket.state is not TicketState.PARKED:
            raise WaitRequired(ticket)
        return
    if body.wait is None:
        return
    if ticket.state is TicketState.PARKED and body.state is None:
        return
    raise ValueError(
        f"{ticket.external_id}: a wait goes with state 'parked', or on a ticket already "
        f"parked; this edit leaves it {(body.state or ticket.state).value}"
    )


def _edit_wait_in_place(
    orch: OrchestrationService, ticket: Ticket, body: UpdateTicketRequest
) -> bool:
    """Replace a parked ticket's wait when the edit leaves it parked. True when it did."""
    if body.wait is None or ticket.state is not TicketState.PARKED:
        return False
    replace_wait(orch.session, ticket, body.wait, actor="human")
    return True


def update_ticket_manual(
    orch: OrchestrationService,
    ticket: Ticket,
    body: UpdateTicketRequest,
    *,
    delivered_elsewhere: str = "",
) -> Ticket:
    """Apply ``body``. ``delivered_elsewhere`` says where the work went when it closes
    the ticket as done with criteria unanswered (`ticket_state_service.choose`); only
    in-process closers pass it, so the REST and MCP edit cannot waive."""
    # Before any field moves: a refusal must leave nothing half-applied.
    _refuse_stray_wait(ticket, body)
    refuse_unasked_awaits(orch.session, ticket, _manual_targets(ticket, body, StageStatus.AWAITING))
    refuse_unrun_running(orch.session, ticket, _manual_targets(ticket, body, StageStatus.RUNNING))
    _apply_operator_edits(ticket, body)

    _apply_workflow_template(orch, ticket, body)

    instance, stages = orch._resolve_stages(ticket)
    _apply_state_edit(orch, ticket, body, delivered_elsewhere=delivered_elsewhere)

    old_parent_id = ticket.parent_ticket_id
    if body.parent_ticket_id is not None:
        reparent_ticket(orch.session, ticket, body.parent_ticket_id.strip() or None)

    if body.branch is not None:
        ticket.branch = body.branch.strip()
        ticket.revision += 1
        ticket.last_updated_by = "human"

    _apply_manual_stage_edits(orch, ticket, instance, stages, body)

    ticket.updated_at = utcnow()
    if instance:
        orch.session.add(instance)
    orch.session.add(ticket)
    orch.session.commit()

    if body.state is not None:
        _settle_manual_state_change(orch, ticket)
    if ticket.parent_ticket_id != old_parent_id:
        # Both parents' child sets changed; neither moves until told to.
        reconcile_lineage(orch.session, old_parent_id)
        reconcile_lineage(orch.session, ticket.parent_ticket_id)
    return ticket


def _manual_targets(ticket: Ticket, body: UpdateTicketRequest, status: StageStatus) -> list[str]:
    """The stages this edit would set to `status`, in `_apply_manual_stage_edits`'s precedence."""
    if body.stage_updates:
        return [key for key, value in body.stage_updates.items() if value == status]
    if body.stage_key and body.stage_status:
        return [body.stage_key] if body.stage_status == status else []
    if body.workflow_stage_status == status:
        return [body.workflow_stage_key or ticket.workflow_stage_key]
    return []


def _apply_manual_stage_edits(
    orch: OrchestrationService,
    ticket: Ticket,
    instance: WorkflowInstance | None,
    stages: list[WorkflowStageDef],
    body: UpdateTicketRequest,
) -> None:
    """The stage half of a manual ticket edit.

    Four mutually exclusive spellings of "move the workflow cursor", in
    precedence order: a batch of stage updates, one stage set explicitly,
    the workflow_stage_* pair, or nothing but a request to recompute.
    Extracted so `update_ticket_manual` stays a readable list of the fields
    a caller may set — the chain is one concern, and it was most of the
    function's complexity.
    """
    if body.stage_updates and instance and stages:
        _apply_manual_stage_updates(
            orch,
            ticket,
            instance,
            stages,
            body.stage_updates,
            auto_state=body.auto_state is True or not ticket.state_locked,
        )
        return
    if body.stage_key and body.stage_status and instance and stages:
        set_stage_status(ticket, instance, stages, body.stage_key, body.stage_status)
        if body.stage_status == StageStatus.PENDING:
            orch.refresh_stage_retry_budget(ticket, body.stage_key)
        return
    if not (instance and stages):
        return
    if not (body.workflow_stage_key or body.workflow_stage_status):
        if body.auto_state is True or not ticket.state_locked:
            orch._reconcile_workflow(ticket, instance, stages)
        return

    _move_workflow_cursor(ticket, instance, stages, body)
    if body.auto_state is True or not ticket.state_locked:
        orch._reconcile_workflow(ticket, instance, stages)


def _move_workflow_cursor(
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    body: UpdateTicketRequest,
) -> None:
    """Point the workflow at a stage, and record the status it is in there.

    The `workflow_stage_key` / `workflow_stage_status` pair, which is the
    operator-facing spelling of "put this ticket on that stage". Split from
    the dispatch above so each stays under the complexity cap; the caller
    owns whether a reconcile follows, because that is true of every branch
    rather than this one.
    """
    stage_map = parse_stage_map(instance, stages)
    if body.workflow_stage_key:
        if body.workflow_stage_key not in stage_map:
            raise ValueError(f"Unknown stage key: {body.workflow_stage_key}")
        ticket.workflow_stage_key = body.workflow_stage_key
        # The stage the cursor lands on keeps the status it already has.
        #
        # Without this it inherited whatever the *previous* cursor was showing,
        # so moving off a `done` stage marked the target done — fabricating a
        # completed stage that had never run. In a milestone about not reporting
        # success the system never had, a cursor move that invents a passed
        # stage is the same defect wearing a different coat, and worse than a
        # silent failure: a silent failure leaves work undone, this leaves it
        # *claimed* (lg-workflow-integrity-659).
        ticket.workflow_stage_status = stage_map[body.workflow_stage_key]
    if body.workflow_stage_status:
        # An explicit status still wins. A caller naming one is asserting it on
        # purpose — that is how the documented recovery from a bad cursor move
        # restores a finished stage.
        ticket.workflow_stage_status = body.workflow_stage_status
    key = ticket.workflow_stage_key
    if key in stage_map:
        stage_map[key] = ticket.workflow_stage_status
        stage_state.rewrite_stages(
            instance,
            serialize_stage_map(stage_map, stages, notes=parse_stage_notes(instance)),
            caller="tickets.ticket_manual_edit._move_workflow_cursor",
        )
    instance.current_stage_key = ticket.workflow_stage_key


def _settle_manual_state_change(orch: OrchestrationService, ticket: Ticket) -> None:
    """What follows a human (or MCP) setting a ticket's state by hand."""
    # Abandoning or finishing a ticket retires its tree too; otherwise the
    # directory and its branch checkout outlive every reason they existed. A
    # premise may keep it, and the reason is on the row either way
    # (`worktrees.unresolved_reason`), which Branch Triage reads back.
    release = release_ticket_worktree(orch.session, ticket)
    if release.answer in (ReleaseAnswer.REFUSED, ReleaseAnswer.PARKED):
        # The NAMED member, never the answer's truth value. The reason is on
        # the row either way (`worktrees.unresolved_reason`, which Branch
        # Triage reads back); this names the ticket beside it, and
        # `loregarden_release_ticket_checkout` is how an agent clears it once
        # the work is known to be discarded.
        logger.warning(
            "%s was closed by hand and its checkout stays on disk: %s",
            ticket.external_id,
            release.detail or release.answer.value,
        )
    # Closing the last open child finishes its parent, and a human closing
    # it by hand is no different from an agent doing so.
    reconcile_ancestors(orch.session, ticket)
    event_bus.publish(
        orch.session,
        EventType.TICKET_STATE_CHANGED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        payload={"state": ticket.state.value, "manual": True},
    )


def _apply_manual_stage_updates(
    orch: OrchestrationService,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stage_updates: dict[str, StageStatus],
    *,
    auto_state: bool,
) -> None:
    stage_map = parse_stage_map(instance, stages)
    for key, status in stage_updates.items():
        if key not in stage_map:
            raise ValueError(f"Unknown stage key: {key}")
        stage_map[key] = status
        if status == StageStatus.PENDING:
            orch.refresh_stage_retry_budget(ticket, key)
    stage_state.rewrite_stages(
        instance,
        serialize_stage_map(stage_map, stages, notes=parse_stage_notes(instance)),
        caller="tickets.ticket_manual_edit._apply_manual_stage_updates",
    )
    if auto_state:
        orch._reconcile_workflow(ticket, instance, stages)
