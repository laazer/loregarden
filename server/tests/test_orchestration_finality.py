"""A driver whose orchestration is already finished does not write to its ticket.

lg-intervention-guards-3116: the reaper finished orch_10f4df while its driver's
triage run was still out; the driver got the run back 18 minutes later and
blocked a ticket two newer orchestrations had moved on to test-design.
"""

from __future__ import annotations

from contextlib import nullcontext
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockOrigin,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    TicketState,
)
from loregarden.services import builtin_orchestrator
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.seed import seed_database
from sqlmodel import Session, select

STAGE = "testing"
REAPED = "Agent run interrupted before completion (server reload or worker stopped)."


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        yield session


@pytest.fixture(name="drive")
def drive_fixture(session: Session) -> tuple[Ticket, OrchestrationRun, AgentRun]:
    """A live builtin drive on STAGE with its run in flight."""
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).one()
    callbacks = OrchestrationCallbackService(session)
    orch_run = callbacks.start_orchestration_run(
        ticket, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, profile_slug="default"
    )
    run = OrchestrationService(session).start_run(
        ticket, stage_key=STAGE, orchestration_run_id=orch_run.id
    )
    run.status = RunStatus.RUNNING
    session.add(run)
    session.commit()
    return ticket, orch_run, run


def _reap(session: Session, orch_run: OrchestrationRun) -> None:
    """Finish the orchestration as the reaper does, from its own session."""
    with Session(session.get_bind()) as other:
        stored = other.get(OrchestrationRun, orch_run.id)
        assert stored is not None
        OrchestrationCallbackService(other)._finish_orchestration_run(
            stored, status=OrchestrationRunStatus.FAILED, message=REAPED
        )


def _ticket_shape(session: Session, ticket: Ticket) -> tuple:
    session.expire_all()
    stored = session.get(Ticket, ticket.id)
    assert stored is not None
    return (stored.state, stored.workflow_stage_key, stored.blocking_issues, stored.block_kind)


def _block(session: Session, ticket: Ticket, orch_run: OrchestrationRun) -> Ticket:
    return OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.AGENT,
        repair=RepairPolicy.withheld("its completion re-armed nothing"),
        stage_key=STAGE,
        message=REAPED,
    )


def test_a_finished_drive_cannot_block_the_ticket(session: Session, drive):
    ticket, orch_run, _ = drive
    _reap(session, orch_run)
    before = _ticket_shape(session, ticket)

    _block(session, ticket, orch_run)

    assert _ticket_shape(session, ticket) == before
    stored = session.get(OrchestrationRun, orch_run.id)
    assert stored is not None
    assert stored.status is OrchestrationRunStatus.FAILED, "its verdict was rewritten"
    assert stored.error_message.startswith(REAPED)
    assert f"Late block on '{STAGE}' refused" in stored.error_message


def test_a_live_drive_still_blocks_the_ticket(session: Session, drive):
    """The control: the guard refuses only a finished drive."""
    ticket, orch_run, _ = drive

    _block(session, ticket, orch_run)

    assert _ticket_shape(session, ticket)[0] is TicketState.BLOCKED


def test_a_drive_finished_while_its_stage_ran_stops_driving(session: Session, drive):
    """The sequential path stops on the late result instead of acting on it."""
    ticket, orch_run, run = drive
    orchestrator = BuiltinOrchestrator(session)

    def execute(agent_run: AgentRun, _ticket: Ticket) -> AgentRun:
        _reap(session, orch_run)
        return OrchestrationService(session).complete_run(
            agent_run, status=RunStatus.FAILED, stderr=REAPED, advance_workflow=False
        )

    with (
        mock.patch.object(orchestrator.orch, "start_run", return_value=run),
        mock.patch.object(orchestrator.executor, "execute", side_effect=execute),
        mock.patch.object(builtin_orchestrator, "supervised", return_value=nullcontext()),
        mock.patch.object(orchestrator.callbacks, "block_ticket") as block,
        mock.patch.object(orchestrator.callbacks, "complete_orchestration") as complete,
    ):
        stop = orchestrator._run_sequential_stage(
            ticket, orch_run, STAGE, auto_approve=False, stop_at_stage_key=None
        )

    assert stop is True
    block.assert_not_called()
    complete.assert_not_called()
    stored = session.get(OrchestrationRun, orch_run.id)
    assert stored is not None
    assert stored.status is OrchestrationRunStatus.FAILED
    assert f"Late result of '{STAGE}' refused" in stored.error_message
