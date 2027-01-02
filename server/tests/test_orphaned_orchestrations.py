"""A ticket's orchestration does not stay running with no driver.

lg-work-model-2853, 2026-12-03: the server restarted while its four reviewers
ran. Boot spared orch_33e493 because their agents were alive, the reattach
supervisor settled review at 20:49, and nothing dispatched the gate. The run
read RUNNING for half an hour until the lease sweep failed it, and the ticket
waited for a person to start it again.

lg-carry-product-3536 widened it past the restart: a RUNNING builtin run is
judged by whether a driver thread of this process is inside it, so the boot
comparison is now only the QUEUED branch's — "the process that claimed this
died" is still the right question for a claim that never started. That is why
the `booted` fixture below is requested by the QUEUED tests alone; while it was
autouse it was what made every shape in this file reachable.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from unittest import mock

import pytest
from loregarden.core.driver_presence import driver_host
from loregarden.models.domain import (
    ExternalHarness,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.orphaned_orchestrations import (
    ORCHESTRATIONS_OUTLIVE_NO_DRIVER,
    ORPHAN_CONTINUE_MESSAGE,
    orphaned_orchestrations,
)
from loregarden.services.queue_lanes import QueueLaneService
from sqlmodel import Session, select
from tests.factories import make_agent_run
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace


def _now() -> datetime:
    """Read per call: the lease predicate reads the real clock, so a time frozen at
    import drifts past the grace while xdist works through earlier tests."""
    return datetime.now(timezone.utc)


@pytest.fixture(name="no_scheduling", autouse=True)
def no_scheduling_fixture() -> Iterator[None]:
    """The repair queues a continuation; nothing here wants the thread that drives it.

    Also marks the process a driver host, which is what makes its empty driver
    registry evidence that a RUNNING run has none (`core.driver_presence`).
    Without it the predicate answers False everywhere, as it does in the CLI.
    """
    with (
        driver_host(),
        mock.patch("loregarden.services.runs.run_service.schedule_orchestration"),
    ):
        yield


@pytest.fixture(name="booted")
def booted_fixture() -> Iterator[datetime]:
    """This process booted half an hour ago.

    Requested, not autouse: only the QUEUED branch still reads the boot time, and
    an autouse boot would let a RUNNING test pass on the inference this ticket
    replaced rather than on the registry.
    """
    booted = _now() - timedelta(minutes=30)
    with mock.patch("loregarden.services.orphaned_orchestrations.booted_at", return_value=booted):
        yield booted


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    QueueLaneService(db_session, max_concurrent=3).slots.initialize_slots()
    return _make_workspace(db_session, tmp_path, "orphans")


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    return _make_ticket(db_session, workspace, external_id="orph-1", title="Reviewed")


def _orchestration(
    session: Session,
    ticket: Ticket,
    *,
    renewed: datetime | None = None,
    external: ExternalHarness | None = None,
    status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
) -> OrchestrationRun:
    """A run the previous process drove, last renewed before this one booted."""
    run = OrchestrationRun(
        run_code=f"orch_{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
        started_at=_now() - timedelta(hours=1),
        last_seen_at=renewed or _now() - timedelta(minutes=50),
        external_harness=external,
        auto_approve=True,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _reviewer(
    session: Session, run: OrchestrationRun, *, status: RunStatus, finished_ago: timedelta
) -> None:
    """The agent that outlived the restart, settled by the reattach supervisor."""
    make_agent_run(
        session,
        workspace_id=run.workspace_id,
        ticket_id=run.ticket_id,
        orchestration_run_id=run.id,
        run_code=f"run_{run.run_code}",
        status=status,
        stage_key="review",
        finished_at=None if status is RunStatus.RUNNING else _now() - finished_ago,
    )


def _continuations(session: Session, ticket: Ticket) -> list[QueuedRun]:
    return list(session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).all())


def test_a_run_whose_last_agent_settled_after_the_restart_is_continued(
    db_session: Session, ticket: Ticket
):
    run = _orchestration(db_session, ticket)
    _reviewer(db_session, run, status=RunStatus.SUCCEEDED, finished_ago=timedelta(minutes=10))

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert (result.found, result.repaired) == (1, 1)
    db_session.refresh(run)
    assert run.status is OrchestrationRunStatus.SUCCEEDED
    assert run.error_message == ORPHAN_CONTINUE_MESSAGE
    [entry] = _continuations(db_session, ticket)
    assert entry.auto_approve is True, "the continuation runs on the old run's terms"
    assert run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER).found == 0


@pytest.mark.parametrize(
    ("why", "setup"),
    [
        (
            "an agent is still working under it",
            lambda s, r: _reviewer(s, r, status=RunStatus.RUNNING, finished_ago=timedelta()),
        ),
        (
            "its agent finished seconds ago, inside the driver's grace",
            lambda s, r: _reviewer(
                s, r, status=RunStatus.SUCCEEDED, finished_ago=timedelta(seconds=20)
            ),
        ),
    ],
    ids=["agent in flight", "inside the grace"],
)
def test_a_run_with_work_under_it_is_not_an_orphan(db_session: Session, ticket: Ticket, why, setup):
    setup(db_session, _orchestration(db_session, ticket))

    assert orphaned_orchestrations(db_session) == [], why


def test_a_queued_claim_renewed_since_boot_is_not_an_orphan(
    db_session: Session, ticket: Ticket, booted: datetime
):
    """The QUEUED branch, which keeps the boot comparison.

    A claim this process made and has spoken for since boot is waiting for a
    lane, not abandoned. RUNNING is judged on the driver registry instead
    (`test_driver_presence.py`), because a renewal is a stamp a stopped driver
    leaves behind.
    """
    run = _orchestration(
        db_session,
        ticket,
        renewed=booted + timedelta(minutes=1),
        status=OrchestrationRunStatus.QUEUED,
    )
    _reviewer(db_session, run, status=RunStatus.SUCCEEDED, finished_ago=timedelta(minutes=10))

    assert orphaned_orchestrations(db_session) == []


def test_a_queued_claim_whose_process_died_is_still_an_orphan(
    db_session: Session, ticket: Ticket, booted: datetime
):
    """And the branch is not dead: a claim last spoken for before boot is gone.

    Deleting the boot comparison outright — rather than scoping it to QUEUED —
    passes every other test in this file and loses this one.
    """
    run = _orchestration(
        db_session,
        ticket,
        renewed=booted - timedelta(minutes=5),
        status=OrchestrationRunStatus.QUEUED,
    )
    _reviewer(db_session, run, status=RunStatus.SUCCEEDED, finished_ago=timedelta(minutes=10))

    assert [v.subject_id for v in orphaned_orchestrations(db_session)] == [run.id]


def test_an_external_harness_is_not_ours_to_continue(db_session: Session, ticket: Ticket):
    _orchestration(db_session, ticket, external=ExternalHarness.CLAUDE_CODE)

    assert orphaned_orchestrations(db_session) == []


def test_a_cancelled_run_is_not_continued(db_session: Session, ticket: Ticket):
    run = _orchestration(db_session, ticket)
    run.cancel_requested_at = _now() - timedelta(minutes=40)
    db_session.add(run)
    db_session.commit()

    assert orphaned_orchestrations(db_session) == []


def test_a_process_that_never_booted_a_server_reads_no_queued_claim_as_orphaned(
    db_session: Session, ticket: Ticket
):
    """The CLI runs the same reconcile code and knows nothing about another process's claim.

    Narrowed to QUEUED on purpose: a RUNNING run *is* judged in such a process
    now, which is the whole of lg-carry-product-3536 — while this read
    `booted_at() is None -> nothing is orphaned`, the invariant reported nothing
    at all outside the server, and that reads exactly like a clean database.
    """
    _orchestration(db_session, ticket, status=OrchestrationRunStatus.QUEUED)

    with mock.patch("loregarden.services.orphaned_orchestrations.booted_at", return_value=None):
        assert orphaned_orchestrations(db_session) == []


@pytest.mark.parametrize("state", [TicketState.DONE, TicketState.BLOCKED, TicketState.PARKED])
def test_a_ticket_that_stopped_meanwhile_is_settled_without_a_continuation(
    db_session: Session, ticket: Ticket, state: TicketState
):
    run = _orchestration(db_session, ticket)
    ticket.state = state
    ticket.blocking_issues = "the review asked a person" if state is TicketState.BLOCKED else ""
    db_session.add(ticket)
    db_session.commit()

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert (result.found, result.repaired) == (1, 1)
    db_session.refresh(run)
    assert run.status in (OrchestrationRunStatus.SUCCEEDED, OrchestrationRunStatus.BLOCKED)
    assert _continuations(db_session, ticket) == []


def test_a_parent_and_its_child_continue_from_the_parent(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """The parent's driver re-runs its children; queueing the child too would race it."""
    child = _make_ticket(db_session, workspace, external_id="orph-2", title="Child")
    child.parent_ticket_id = ticket.id
    db_session.add(child)
    db_session.commit()
    parent_run = _orchestration(db_session, ticket)
    child_run = _orchestration(db_session, child)

    [violation] = orphaned_orchestrations(db_session)
    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert violation.subject_id == parent_run.id
    assert result.repaired == 1
    db_session.refresh(child_run)
    assert child_run.status is not OrchestrationRunStatus.RUNNING
    assert len(_continuations(db_session, ticket)) == 1
    assert _continuations(db_session, child) == []
