"""A closed ticket's orchestration does not keep its lane (lg-carry-product-3347).

lg-carry-product-820, 2026-12-15: orch_f0c3fd closed the ticket `done` at 02:31
and orch_466d88, a second run dispatched while the first was blocked, read
RUNNING for 59 minutes over it — holding the initiative autopilot's only lane
until the lease sweep failed it, against a ticket that had succeeded.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.closed_ticket_orchestrations import (
    CLOSED_TICKET_MESSAGE,
    ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET,
    orchestrations_outlive_no_closed_ticket,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.queue_lanes import QueueLaneService
from sqlmodel import Session
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    QueueLaneService(db_session, max_concurrent=3).slots.initialize_slots()
    return _make_workspace(db_session, tmp_path, "closedorch")


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    return _make_ticket(db_session, workspace, external_id="clo-1", title="Landed and closed")


def _close(session: Session, ticket: Ticket, *, ago: timedelta) -> None:
    ticket.state = TicketState.DONE
    ticket.resolved_at = _now() - ago
    session.add(ticket)
    session.commit()


def _run(
    session: Session,
    ticket: Ticket,
    *,
    status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
) -> OrchestrationRun:
    run = OrchestrationRun(
        run_code=f"orch_{ticket.external_id}_{status.value}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
        current_stage_key="done",
        started_at=_now() - timedelta(hours=1),
        last_seen_at=_now() - timedelta(minutes=40),
        auto_approve=True,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def test_a_run_left_active_over_a_closed_ticket_is_finished(db_session: Session, ticket: Ticket):
    run = _run(db_session, ticket)
    _close(db_session, ticket, ago=timedelta(minutes=30))

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET)

    assert (result.found, result.repaired) == (1, 1)
    db_session.refresh(run)
    assert run.status is OrchestrationRunStatus.SUCCEEDED
    assert run.error_message == CLOSED_TICKET_MESSAGE
    assert run.finished_at is not None
    assert run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET).found == 0


def test_a_queued_run_counts_too_because_it_already_holds_the_lane(
    db_session: Session, ticket: Ticket
):
    run = _run(db_session, ticket, status=OrchestrationRunStatus.QUEUED)
    _close(db_session, ticket, ago=timedelta(minutes=30))

    [violation] = orchestrations_outlive_no_closed_ticket(db_session)

    assert violation.subject_id == run.id
    assert "is done" in violation.detail


def test_a_driver_closing_its_own_ticket_is_inside_the_grace(db_session: Session, ticket: Ticket):
    """The normal finish: the ticket closes and the same loop turn ends its run."""
    _run(db_session, ticket)
    _close(db_session, ticket, ago=timedelta(seconds=10))

    assert orchestrations_outlive_no_closed_ticket(db_session) == []


def test_an_open_ticket_is_never_reported(db_session: Session, ticket: Ticket):
    _run(db_session, ticket)

    assert orchestrations_outlive_no_closed_ticket(db_session) == []


def test_a_finished_run_over_a_closed_ticket_is_never_reported(db_session: Session, ticket: Ticket):
    _run(db_session, ticket, status=OrchestrationRunStatus.SUCCEEDED)
    _close(db_session, ticket, ago=timedelta(hours=1))

    assert orchestrations_outlive_no_closed_ticket(db_session) == []
