"""A plan being replaced neither orders its ticket nor keeps it waiting (blob-sprite-studio-218)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from loregarden.models.domain import (
    AgentRun,
    ArtifactKind,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.dependency_hold import holding_prerequisites, record_hold
from loregarden.services.dependency_release import releasable_tickets
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.replaced_plan import (
    drop_replaced_plan_waits,
    plan_is_being_replaced,
    tickets_held_by_a_replaced_plan,
)
from loregarden.services.requeue import requeue_stage
from loregarden.services.sibling_overlap_order import order_after_overlapping_siblings
from loregarden.services.spec_snapshot import stamp_run_spec
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds

SHARED = "server/loregarden/services/land_ticket.py"
OLD, NEW = ["The old criterion"], ["A criterion the planner never saw"]


@pytest.fixture(name="planned")
def planned_fixture(db_session: Session) -> tuple[Ticket, Ticket, AgentRun]:
    """A sibling in flight, and a ticket whose finished plan waits for it."""
    seeded = db_session.exec(select(Ticket)).first()
    milestone = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="ms-replaced",
        work_item_type=WorkItemType.MILESTONE,
    )
    sibling, ticket = (
        make_ticket(
            db_session,
            workspace_id=seeded.workspace_id,
            external_id=f"replaced-{name}",
            parent_ticket_id=milestone.id,
            state=TicketState.IN_PROGRESS,
        )
        for name in ("sibling", "ticket")
    )
    _attach_plan(db_session, sibling, [SHARED], run=None)
    OrchestrationService(db_session).ensure_workflow_instance(ticket)
    ticket.acceptance_criteria_json = json.dumps(OLD)
    run = _start_plan_run(db_session, ticket)
    _attach_plan(db_session, ticket, [SHARED], run=run)
    _finish(db_session, ticket, run, StageStatus.PENDING)
    assert _waits_on(db_session, ticket) == {sibling.id}
    return sibling, ticket, run


def _start_plan_run(session: Session, ticket: Ticket) -> AgentRun:
    ticket.workflow_stage_key = "plan"
    ticket.workflow_stage_status = StageStatus.RUNNING
    run = AgentRun(
        run_code=f"plan-{utcnow().timestamp()}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key="plan",
        status=RunStatus.RUNNING,
    )
    session.add_all([ticket, run])
    session.commit()
    stamp_run_spec(session, run, ticket)
    return run


def _finish(session: Session, ticket: Ticket, run: AgentRun, stage: StageStatus) -> None:
    run.status = RunStatus.SUCCEEDED
    ticket.workflow_stage_status = stage
    session.add_all([ticket, run])
    session.commit()


def _attach_plan(session: Session, ticket: Ticket, files: list[str], *, run: AgentRun | None):
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={
            "approach": "x",
            "modules_touched": files,
            "premises_checked": [{"claim": "x", "checked": "x.py:1", "holds": True}],
        },
        run_id=run.id if run else None,
    )


def _waits_on(session: Session, ticket: Ticket) -> set[str]:
    return set(
        session.exec(
            select(TicketDependency.depends_on_ticket_id).where(
                TicketDependency.ticket_id == ticket.id
            )
        ).all()
    )


def _change_criteria(session: Session, ticket: Ticket) -> None:
    ticket.acceptance_criteria_json = json.dumps(NEW)
    session.add(ticket)
    session.commit()
    assert load_criteria(ticket.acceptance_criteria_json) == NEW


def _requeue(session: Session, ticket: Ticket, actor: str) -> None:
    requeue_stage(
        session,
        OrchestrationService(session),
        ticket,
        stage_key="plan",
        reason="plan it again",
        actor=actor,
        state=TicketState.IN_PROGRESS,
    )


def _repair(session: Session) -> int:
    return drop_replaced_plan_waits(session, tickets_held_by_a_replaced_plan(session))


def test_a_ticket_whose_criteria_changed_is_replanned_not_held_by_its_old_plan(db_session, planned):
    """218 end to end: the old plan's wait goes, the replan is not re-ordered on
    that plan, and the new plan's own files decide."""
    _sibling, ticket, _run = planned
    record_hold(db_session, ticket, holding_prerequisites(db_session, ticket), stage_key="plan")
    _change_criteria(db_session, ticket)

    assert _repair(db_session) == 1
    assert _waits_on(db_session, ticket) == set()
    assert OrchestratorDecision.DROPPED_REPLACED_PLAN_WAITS.value in decision_kinds(
        db_session, ticket.id
    )
    assert ticket in releasable_tickets(db_session)

    replan = _start_plan_run(db_session, ticket)
    ordering = order_after_overlapping_siblings(db_session, ticket, stage_key="plan")
    assert ordering.ordered == () and _waits_on(db_session, ticket) == set()

    _attach_plan(db_session, ticket, ["server/elsewhere.py"], run=replan)
    _finish(db_session, ticket, replan, StageStatus.DONE)
    assert _waits_on(db_session, ticket) == set()
    assert tickets_held_by_a_replaced_plan(db_session) == []


def test_a_new_plan_that_still_overlaps_is_ordered_when_attached_and_stays_so(db_session, planned):
    sibling, ticket, _run = planned
    _change_criteria(db_session, ticket)
    _repair(db_session)

    replan = _start_plan_run(db_session, ticket)
    _attach_plan(db_session, ticket, [SHARED], run=replan)
    _finish(db_session, ticket, replan, StageStatus.PENDING)

    assert _waits_on(db_session, ticket) == {sibling.id}
    assert _repair(db_session) == 0, "a settled replan would be released and planned forever"


@pytest.mark.parametrize("actor", ["human", "mcp"])
def test_a_plan_a_person_sent_back_is_being_replaced(db_session, planned, actor):
    _sibling, ticket, _run = planned
    _requeue(db_session, ticket, actor)

    assert _repair(db_session) == 1
    assert _waits_on(db_session, ticket) == set()


@pytest.mark.parametrize("actor", [None, "orchestrator", "workflow"])
def test_a_plan_its_gate_bounced_still_holds_its_ticket(db_session, planned, actor):
    """The stage is open again but the plan stands; dropping its waits would
    release the ticket, plan it again and meet the same gate."""
    sibling, ticket, _run = planned
    if actor:
        _requeue(db_session, ticket, actor)

    assert not plan_is_being_replaced(db_session, ticket)
    assert _repair(db_session) == 0
    assert _waits_on(db_session, ticket) == {sibling.id}


def test_a_criterion_reworded_after_planning_leaves_the_plan_standing(db_session, planned):
    """Later stages reword criteria; the plan being built to keeps its order."""
    sibling, ticket, _run = planned
    ticket.workflow_stage_key = "implement"
    _change_criteria(db_session, ticket)

    assert _repair(db_session) == 0
    assert _waits_on(db_session, ticket) == {sibling.id}


def test_a_wait_a_person_linked_is_kept(db_session, planned):
    sibling, ticket, _run = planned
    chosen = make_ticket(
        db_session, workspace_id=ticket.workspace_id, external_id="replaced-chosen"
    )
    TicketDependencyService(db_session).add_dependency(ticket.id, chosen.id)
    _change_criteria(db_session, ticket)

    assert _repair(db_session) == 1
    assert _waits_on(db_session, ticket) == {chosen.id}


def test_a_ticket_that_has_written_keeps_its_order(db_session, planned):
    sibling, ticket, run = planned
    run.changed_paths_json = json.dumps([SHARED])
    run.changed_paths_recorded_at = utcnow() - timedelta(minutes=1)
    db_session.add(run)
    _change_criteria(db_session, ticket)

    assert _repair(db_session) == 0
    assert _waits_on(db_session, ticket) == {sibling.id}


@pytest.mark.parametrize("status", [StageStatus.AWAITING, StageStatus.DONE])
def test_a_plan_whose_stage_is_not_open_still_holds_its_ticket(db_session, planned, status):
    """Awaiting a sign-off or accepted: nothing is rewriting it."""
    sibling, ticket, _run = planned
    ticket.workflow_stage_status = status
    _change_criteria(db_session, ticket)

    assert _repair(db_session) == 0
    assert _waits_on(db_session, ticket) == {sibling.id}


def test_a_plan_attached_after_criteria_moved_under_its_run_is_ordered(db_session, planned):
    """The run writing it is still going, so it is the new plan, not the old one."""
    sibling, ticket, _run = planned
    _requeue(db_session, ticket, "human")
    _repair(db_session)
    replan = _start_plan_run(db_session, ticket)
    ticket.acceptance_criteria_json = json.dumps([*NEW, "Another"])
    db_session.add(ticket)
    db_session.commit()

    _attach_plan(db_session, ticket, [SHARED], run=replan)

    assert _waits_on(db_session, ticket) == {sibling.id}


def test_a_requeue_is_spent_by_the_plan_it_asked_for(db_session, planned):
    """A person's requeue replaces one plan, not every plan after it."""
    sibling, ticket, _run = planned
    _requeue(db_session, ticket, "human")
    _repair(db_session)
    replan = _start_plan_run(db_session, ticket)
    _attach_plan(db_session, ticket, [SHARED], run=replan)
    _finish(db_session, ticket, replan, StageStatus.PENDING)

    assert _repair(db_session) == 0
    assert _waits_on(db_session, ticket) == {sibling.id}
