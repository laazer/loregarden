"""A rejected gate parks its ticket for a person, and any start takes it back out."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.wait_tables import WaitKind, WaitSettlement
from loregarden.services.dependency_release import WAITING_TAG, mark_parked_waits
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.queue_admission import QueueAdmissionService
from loregarden.services.rejected_gate_invariant import (
    park_idle_rejections,
    rejected_gates_left_idle,
)
from loregarden.services.tickets.ticket_tags import load_tags
from loregarden.services.tickets.ticket_waits import open_wait
from loregarden.services.waiting_board import waiting_board
from loregarden.services.workflow_state import set_stage_status
from tests.test_workflow_gate_reject_reroute import _setup_playtest_ticket


@pytest.fixture
def gated(db_session):
    ticket, _, _, approval = _setup_playtest_ticket(db_session)
    return ticket, approval


@pytest.fixture
def rejected(db_session, gated):
    ticket, approval = gated
    ApprovalService(db_session).resolve(
        approval.id, approved=False, response_text="The jump is floaty"
    )
    db_session.refresh(ticket)
    return ticket


def _live_run(db_session, ticket, status=OrchestrationRunStatus.RUNNING):
    run = OrchestrationRun(
        run_code=f"orch_{status.value}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
    )
    db_session.add(run)
    db_session.commit()
    return run


def test_a_rejected_gate_parks_the_ticket_for_a_person(db_session, rejected):
    assert rejected.state is TicketState.PARKED
    assert (rejected.workflow_stage_key, rejected.workflow_stage_status) == (
        "implement",
        StageStatus.PENDING,
    )
    assert not rejected.state_locked
    assert rejected.blocking_issues == "The jump is floaty"
    wait = open_wait(db_session, rejected.id)
    assert wait is not None and wait.kind is WaitKind.PERSON
    assert "Continue Run" in wait.reason
    assert "The jump is floaty" in wait.reason


def test_the_waiting_page_lists_it_under_you(db_session, rejected):
    from loregarden.models.domain import Workspace

    board = waiting_board(db_session, db_session.get(Workspace, rejected.workspace_id))
    assert rejected.id in [row["ticket"]["id"] for row in board["groups"]["you"]]


def test_a_rejected_rework_pause_parks_too(db_session):
    ticket, instance, stages, approval = _setup_playtest_ticket(db_session)
    set_stage_status(ticket, instance, stages, "playtest", StageStatus.BLOCKED)
    db_session.add(ticket)
    db_session.add(instance)
    approval.kind = ApprovalKind.REWORK_PAUSE
    db_session.add(approval)
    db_session.commit()

    ApprovalService(db_session).resolve(approval.id, approved=False, response_text="finish AC5")

    db_session.refresh(ticket)
    assert ticket.state is TicketState.PARKED


def test_ignoring_a_gate_parks_too(db_session, gated):
    """Ignore runs the reject route, so it leaves the same thing waiting."""
    ticket, approval = gated
    ApprovalService(db_session).ignore(approval.id, reason="wrong build")
    db_session.refresh(ticket)
    assert ticket.state is TicketState.PARKED


def test_an_approved_gate_does_not_park(db_session, gated):
    ticket, approval = gated
    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        ApprovalService(db_session).resolve(
            approval.id, approved=True, route_to_stage_key="implement"
        )
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert open_wait(db_session, ticket.id) is None


def test_a_live_orchestration_keeps_the_rework(db_session, gated):
    ticket, approval = gated
    _live_run(db_session, ticket)
    ApprovalService(db_session).resolve(approval.id, approved=False, response_text="again")
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS


def _start_orchestration(db_session, ticket):
    OrchestrationCallbackService(db_session).start_orchestration_run(
        ticket, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="p"
    )


def _adopt_a_claim(db_session, ticket):
    callbacks = OrchestrationCallbackService(db_session)
    callbacks.claim_orchestration_run(
        ticket, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="p"
    )
    _start_orchestration(db_session, ticket)


def _start_one_stage(db_session, ticket):
    OrchestrationService(db_session).start_run(ticket, stage_key="implement")


def _open_a_gate(db_session, ticket):
    OrchestrationService(db_session).enter_human_gate(ticket, stage_key="playtest")


_STARTS = {
    "orchestration": _start_orchestration,
    "claim": _adopt_a_claim,
    "stage": _start_one_stage,
    "gate": _open_a_gate,
}


@pytest.mark.parametrize("start", sorted(_STARTS))
@pytest.mark.parametrize("pinned", [False, True])
def test_every_start_takes_the_ticket_out_of_parked(db_session, rejected, start, pinned):
    """`pinned` is a ticket parked by hand: its pin would hold `in_progress` for good."""
    rejected.state_locked = pinned
    db_session.add(rejected)
    db_session.commit()
    wait = open_wait(db_session, rejected.id)

    _STARTS[start](db_session, rejected)

    db_session.refresh(rejected)
    db_session.refresh(wait)
    assert rejected.state is TicketState.IN_PROGRESS
    assert not rejected.state_locked
    assert wait.settled_how is WaitSettlement.CLEARED


def test_a_run_waiting_in_line_no_longer_waits_on_a_person(db_session, rejected):
    with patch("loregarden.services.queue_admission.claim_free_slot", return_value=None):
        reservation = QueueAdmissionService(db_session).reserve_orchestration(rejected)
    assert not reservation.admitted
    db_session.refresh(rejected)
    assert rejected.state is TicketState.IN_PROGRESS


def test_landing_prerequisites_does_not_start_rejected_rework(db_session, rejected):
    """The tag is what `dependency_release` resumes on."""
    other = Ticket(
        external_id="unfinished-prerequisite",
        workspace_id=rejected.workspace_id,
        title="prerequisite",
        state=TicketState.IN_PROGRESS,
    )
    db_session.add(other)
    db_session.commit()
    db_session.add(TicketDependency(ticket_id=rejected.id, depends_on_ticket_id=other.id))
    db_session.commit()

    mark_parked_waits(db_session)

    db_session.refresh(rejected)
    assert WAITING_TAG not in load_tags(rejected.tags_json)


@pytest.fixture
def left_idle(db_session, gated):
    """Rejected under a drive of its own that then ended: routed back, not parked."""
    ticket, approval = gated
    run = _live_run(db_session, ticket)
    ApprovalService(db_session).resolve(approval.id, approved=False, response_text="again")
    run.status = OrchestrationRunStatus.SUCCEEDED
    db_session.add(run)
    db_session.commit()
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    return ticket


def test_the_sweep_parks_a_rejection_left_idle_once(db_session, left_idle):
    violations = rejected_gates_left_idle(db_session)
    assert [v.subject_id for v in violations] == [left_idle.id]

    assert park_idle_rejections(db_session, violations) == 1

    db_session.refresh(left_idle)
    assert left_idle.state is TicketState.PARKED
    assert rejected_gates_left_idle(db_session) == []


def test_the_sweep_leaves_rework_that_ran(db_session, left_idle):
    db_session.add(
        AgentRun(
            run_code="run_rework",
            ticket_id=left_idle.id,
            workspace_id=left_idle.workspace_id,
            agent_id="implementer",
            stage_key="implement",
            status=RunStatus.FAILED,
            created_at=utcnow() + timedelta(seconds=1),
        )
    )
    db_session.commit()
    assert rejected_gates_left_idle(db_session) == []


def test_the_sweep_does_not_repark_what_a_person_moved_out(db_session, rejected):
    from loregarden.services.tickets.ticket_state_service import choose

    choose(db_session, rejected, TicketState.IN_PROGRESS, actor="human")
    db_session.commit()
    assert rejected_gates_left_idle(db_session) == []


def test_the_sweep_reads_the_latest_answer(db_session, left_idle):
    db_session.add(
        Approval(
            ticket_id=left_idle.id,
            workspace_id=left_idle.workspace_id,
            kind=ApprovalKind.WORKFLOW_GATE,
            stage_key="playtest",
            title="second look",
            status=ApprovalStatus.APPROVED,
            resolved_at=utcnow() + timedelta(seconds=1),
        )
    )
    db_session.commit()
    assert rejected_gates_left_idle(db_session) == []
