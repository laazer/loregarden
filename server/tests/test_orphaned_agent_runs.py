"""A leftover RUNNING child is not live work once its orchestration has ended.

External-harness reviewers do not renew a lease, so the lease reaper never
touches them. The parent going terminal is the signal they are residue — the
row that made ticket 546 read Running on the home board after the queue was
already idle.
"""

import subprocess
import sys
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    WorkItemType,
)
from loregarden.services import process_identity
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.reconciliation import reconcile_once
from loregarden.services.runs.run_interruption import ORPHAN_OF_TERMINAL_ORCH_MESSAGE
from loregarden.services.runs.run_service import (
    fail_interrupted_orchestration_runs,
    settle_orphaned_agent_runs,
)
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session
from tests.process_probe import stamp_of


def _ticket(session: Session) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title="orphan child run",
        work_item_type=WorkItemType.MILESTONE,
    )


def _orch(session: Session, ticket: Ticket, status: OrchestrationRunStatus) -> OrchestrationRun:
    run = OrchestrationRun(
        run_code="orch-orphan",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _child(
    session: Session,
    ticket: Ticket,
    orch: OrchestrationRun,
    *,
    pid: int | None = None,
    identity: str = "",
) -> AgentRun:
    run = AgentRun(
        run_code="run-orphan-child",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        status=RunStatus.RUNNING,
        orchestration_run_id=orch.id,
        agent_pid=pid,
        agent_pid_identity=identity,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def test_a_running_child_of_a_failed_orchestration_is_failed(db_session):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.FAILED)
    child = _child(db_session, ticket, orch)

    settled = settle_orphaned_agent_runs(db_session)

    assert [run.id for run in settled] == [child.id]
    db_session.refresh(child)
    assert child.status == RunStatus.FAILED
    assert child.stderr == ORPHAN_OF_TERMINAL_ORCH_MESSAGE


def test_a_running_child_of_a_live_orchestration_is_spared(db_session):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch)

    assert settle_orphaned_agent_runs(db_session) == []
    db_session.refresh(child)
    assert child.status == RunStatus.RUNNING


def test_finishing_an_orchestration_fails_its_in_flight_children(db_session):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch)

    OrchestrationCallbackService(db_session).complete_orchestration(
        orch, ticket, status=OrchestrationRunStatus.FAILED, message="stopped"
    )

    db_session.refresh(child)
    assert child.status == RunStatus.FAILED
    assert child.stderr == ORPHAN_OF_TERMINAL_ORCH_MESSAGE


def test_the_periodic_sweep_settles_orphans_and_spares_live_work(db_session):
    ticket = _ticket(db_session)
    dead = _orch(db_session, ticket, OrchestrationRunStatus.FAILED)
    orphan = _child(db_session, ticket, dead)
    live_ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="live sibling",
        work_item_type=WorkItemType.MILESTONE,
    )
    live_orch = OrchestrationRun(
        run_code="orch-live",
        ticket_id=live_ticket.id,
        workspace_id=live_ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add(live_orch)
    db_session.commit()
    db_session.refresh(live_orch)
    live = AgentRun(
        run_code="run-live-child",
        ticket_id=live_ticket.id,
        workspace_id=live_ticket.workspace_id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
        orchestration_run_id=live_orch.id,
    )
    db_session.add(live)
    db_session.commit()

    assert reconcile_once(db_session) == []

    db_session.refresh(orphan)
    db_session.refresh(live)
    assert orphan.status == RunStatus.FAILED
    assert live.status == RunStatus.RUNNING


@pytest.fixture(name="sleeper")
def sleeper_fixture():
    """A real live process to identify, killed when the test ends."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait(timeout=5)


# 757. On 2026-09-16 an implementer booted the app against the live database
# from inside its own run; the lifespan's orchestration reaper failed the
# orchestration that had spawned it, and the parent's completion failed the
# implementer's row as an orphan — while pid 62071 went on to pass its gate.
# A process that is verifiably still the run's is not residue at either end
# of the edge.


def test_the_orchestration_reaper_spares_a_run_whose_agent_process_is_alive(db_session, sleeper):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch, pid=sleeper.pid, identity=stamp_of(sleeper.pid))

    assert fail_interrupted_orchestration_runs(db_session) == []

    db_session.refresh(orch)
    db_session.refresh(child)
    assert orch.status == OrchestrationRunStatus.RUNNING
    assert child.status == RunStatus.RUNNING


def test_the_orchestration_reaper_still_fails_a_run_whose_agent_process_is_gone(db_session):
    """Not routed through `process_probe`.

    This is a reaper test, not a test of the `ps -o lstart=` contract, and the
    reading it needs is GONE. A real `ps` too busy to answer within
    `_PS_TIMEOUT_SECONDS` reads UNKNOWN, which the reaper correctly spares — so
    under load the assertions below go false instead of skipping. Patching `ps`
    to the answer a dead pid gets makes GONE deterministic with no subprocess.
    """
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    # A pid nothing is behind: `liveness` answers GONE for it.
    child = _child(db_session, ticket, orch, pid=2**22 - 1, identity="not-a-live-process")

    with mock.patch.object(
        process_identity.subprocess,
        "run",
        return_value=subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=""),
    ):
        failed = fail_interrupted_orchestration_runs(db_session)

    assert [run.id for run in failed] == [orch.id]
    db_session.refresh(child)
    assert child.status == RunStatus.FAILED


def test_finishing_an_orchestration_leaves_a_live_child_process_its_row(db_session, sleeper):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch, pid=sleeper.pid, identity=stamp_of(sleeper.pid))

    OrchestrationCallbackService(db_session).complete_orchestration(
        orch, ticket, status=OrchestrationRunStatus.FAILED, message="stopped"
    )

    db_session.refresh(child)
    assert child.status == RunStatus.RUNNING
    # ...and the periodic orphan sweep respects the same fact.
    assert settle_orphaned_agent_runs(db_session) == []
    db_session.refresh(child)
    assert child.status == RunStatus.RUNNING


# 862. A `ps` that cannot answer is not evidence the process is gone. Every
# reaper above spares a verified-live process; each must spare an unverifiable
# one too, rather than fail a row that may have a working agent behind it.


def _ps_times_out(args, *rest, **kwargs):
    raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 5))


def test_the_orchestration_reaper_spares_a_run_ps_cannot_answer_about(db_session, sleeper):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch, pid=sleeper.pid, identity=stamp_of(sleeper.pid))

    with mock.patch.object(process_identity.subprocess, "run", _ps_times_out):
        assert fail_interrupted_orchestration_runs(db_session) == []

    db_session.refresh(child)
    assert child.status == RunStatus.RUNNING


def test_finishing_an_orchestration_spares_a_child_ps_cannot_answer_about(db_session, sleeper):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket, OrchestrationRunStatus.RUNNING)
    child = _child(db_session, ticket, orch, pid=sleeper.pid, identity=stamp_of(sleeper.pid))

    with mock.patch.object(process_identity.subprocess, "run", _ps_times_out):
        OrchestrationCallbackService(db_session).complete_orchestration(
            orch, ticket, status=OrchestrationRunStatus.FAILED, message="stopped"
        )
        db_session.refresh(child)
        assert child.status == RunStatus.RUNNING
        assert settle_orphaned_agent_runs(db_session) == []

    db_session.refresh(child)
    assert child.status == RunStatus.RUNNING
