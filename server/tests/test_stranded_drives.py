"""A drive the control plane ends between two stages does not strand its ticket.

blob-nightly-canary-2-238, 2026-12-07: the driver died advancing past a finished
`ui-design` (a locked database at the gate's lease release, then a second raise
blocking on the failed session), the lease sweep failed the run, and the ticket
sat for eight hours with nothing driving it. lg-run-durability-3087 and
lg-workflow-integrity-3069 sat the same way after a restart failed their runs
seconds after `implement` succeeded.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from unittest import mock

import pytest
from loregarden.models.domain import (
    ExternalHarness,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.interruption_messages import (
    INTERRUPTED_RUN_MESSAGE,
    ORCHESTRATION_LEASE_EXPIRED_PREFIX,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.stages.stage_transient_retry import record_transient_retry
from loregarden.services.stranded_drives import FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES
from sqlmodel import Session, select
from tests.factories import make_agent_run
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace, _profile

LEASE_EXPIRED = f"{ORCHESTRATION_LEASE_EXPIRED_PREFIX}: no agent run is in flight."


def _now() -> datetime:
    """Naive UTC, as the ORM stores every timestamp."""
    return utcnow()


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    QueueLaneService(db_session, max_concurrent=3).slots.initialize_slots()
    return _make_workspace(db_session, tmp_path, "stranded")


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    return _make_ticket(db_session, workspace, external_id="strand-1", title="Stranded")


def _finished_stage(session: Session, ticket: Ticket) -> Ticket:
    """The ticket as a drive leaves it: its first stage done, the cursor on it."""
    make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"run_{ticket.external_id}",
        stage_key="work",
        created_at=_now() - timedelta(minutes=20),
        finished_at=_now() - timedelta(minutes=5),
    )
    ticket.state = TicketState.IN_PROGRESS
    ticket.workflow_stage_key = "work"
    ticket.workflow_stage_status = StageStatus.DONE
    session.add(ticket)
    session.commit()
    return ticket


def _failed_drive(
    session: Session,
    ticket: Ticket,
    *,
    message: str = INTERRUPTED_RUN_MESSAGE,
    code: str = "orch_dead",
    last_seen_at: datetime | None = None,
) -> OrchestrationRun:
    run = OrchestrationRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.FAILED,
        error_message=message,
        auto_approve=True,
        timeout_override_seconds=77,
        started_at=_now() - timedelta(minutes=30),
        last_seen_at=last_seen_at or _now() - timedelta(minutes=4),
        finished_at=_now() - timedelta(minutes=4),
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _queued(session: Session, ticket: Ticket) -> list[QueuedRun]:
    return list(session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).all())


@pytest.mark.parametrize("message", [INTERRUPTED_RUN_MESSAGE, LEASE_EXPIRED])
def test_a_drive_failed_after_its_stage_finished_is_queued_to_continue_on_its_terms(
    db_session: Session, ticket: Ticket, message: str
):
    _finished_stage(db_session, ticket)
    _failed_drive(db_session, ticket, message=message)

    result = run_invariant(db_session, FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES)

    assert (result.found, result.repaired) == (1, 1)
    [entry] = _queued(db_session, ticket)
    assert entry.status is QueuePosition.QUEUED
    assert (entry.auto_approve, entry.timeout_seconds) == (True, 77)
    assert run_invariant(db_session, FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES).found == 0, (
        "a queued continuation already owes the ticket its drive"
    )


def _cancelled(session: Session, ticket: Ticket) -> None:
    run = _failed_drive(session, ticket)
    run.cancel_requested_at = _now()
    session.add(run)
    session.commit()


def _external(session: Session, ticket: Ticket) -> None:
    run = _failed_drive(session, ticket)
    run.external_harness = ExternalHarness.CLAUDE_CODE
    session.add(run)
    session.commit()


def _still_running(session: Session, ticket: Ticket) -> None:
    _failed_drive(session, ticket)
    live = _failed_drive(session, ticket, code="orch_live")
    live.status = OrchestrationRunStatus.RUNNING
    session.add(live)
    session.commit()


def _paused_in_lane(session: Session, ticket: Ticket) -> None:
    _failed_drive(session, ticket)
    session.add(
        QueuedRun(
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            slot_number=1,
            position=1,
            status=QueuePosition.PAUSED,
        )
    )
    session.commit()


def _run_by_hand_since(session: Session, ticket: Ticket) -> None:
    _failed_drive(session, ticket)
    make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="run_by_hand",
        stage_key="work",
        created_at=_now(),
    )


def _idle_held(session: Session, ticket: Ticket) -> None:
    """Two drives in a row expired having started nothing: a person's to resolve."""
    for code in ("orch_idle_1", "orch_idle_2"):
        run = _failed_drive(session, ticket, message=LEASE_EXPIRED, code=code)
        run.last_seen_at = None
        session.add(run)
        session.commit()


def _blocked_stage(session: Session, ticket: Ticket) -> None:
    _failed_drive(session, ticket)
    ticket.workflow_stage_status = StageStatus.BLOCKED
    session.add(ticket)
    session.commit()


@pytest.mark.parametrize(
    ("why", "setup"),
    [
        ("a person cancelled the drive", _cancelled),
        (
            "the drive failed for its own reason",
            lambda s, t: _failed_drive(s, t, message="Stage 'work' exceeded its budget"),
        ),
        ("a terminal agent drove it", _external),
        ("another drive is running", _still_running),
        ("a person paused its lane entry", _paused_in_lane),
        ("a stage was run by hand after the drive failed", _run_by_hand_since),
        ("its drives keep dying having started nothing", _idle_held),
        ("its stage is blocked, which recovery owns", _blocked_stage),
    ],
)
def test_a_ticket_somebody_else_answers_for_is_left_alone(
    db_session: Session,
    ticket: Ticket,
    why: str,
    setup: Callable[[Session, Ticket], object],
):
    _finished_stage(db_session, ticket)
    setup(db_session, ticket)

    assert run_invariant(db_session, FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES).found == 0, why
    assert [e for e in _queued(db_session, ticket) if e.status is QueuePosition.QUEUED] == []


def _rearmed_stage(session: Session, ticket: Ticket, *, marked: bool) -> Ticket:
    """The ticket as the lease sweep leaves it: its run failed, its stage PENDING again.

    ``marked``: whether the re-arm marker names that run, as `rearmed_for_transient_retry`
    writes it. A run cancelled by a person leaves the stage PENDING with no marker.
    """
    run = make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"run_{ticket.external_id}",
        stage_key="work",
        created_at=_now() - timedelta(minutes=20),
        finished_at=_now() - timedelta(minutes=5),
    )
    if marked:
        record_transient_retry(
            session, ticket.id, "work", run_id=run.id, reason="lease", message="lease expired"
        )
    ticket.state = TicketState.BACKLOG
    ticket.workflow_stage_key = "work"
    ticket.workflow_stage_status = StageStatus.PENDING
    session.add(ticket)
    session.commit()
    return ticket


def test_a_drive_failed_while_its_stage_waited_for_a_transient_retry_is_continued(
    db_session: Session, ticket: Ticket
):
    """lg-workflow-integrity-3274: the sweep re-armed the stage for the drive, and a
    restart failed the drive; boot resumes only blocked stages, so nothing else will."""
    _rearmed_stage(db_session, ticket, marked=True)
    _failed_drive(db_session, ticket)

    result = run_invariant(db_session, FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES)

    assert (result.found, result.repaired) == (1, 1)
    [entry] = _queued(db_session, ticket)
    assert entry.status is QueuePosition.QUEUED


def test_a_pending_stage_nobody_re_armed_is_left_alone(db_session: Session, ticket: Ticket):
    """A stage PENDING for another reason (a person's cancel) is not the drive's to resume."""
    _rearmed_stage(db_session, ticket, marked=False)
    _failed_drive(db_session, ticket)

    assert run_invariant(db_session, FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES).found == 0
    assert _queued(db_session, ticket) == []


def test_a_failed_flush_at_the_run_boundary_still_blocks_the_ticket(
    db_session: Session, ticket: Ticket
):
    """The flush fails as the locked gate-lease release did, leaving the session
    refusing every statement until it is rolled back."""

    def _flush_fails(orchestrator: BuiltinOrchestrator, *_args, **_kwargs):
        orchestrator.session.add(
            Ticket(external_id="orphan-1", workspace_id="no-such-workspace", title="x")
        )
        orchestrator.session.flush()

    with mock.patch.object(
        BuiltinOrchestrator, "_advance_after_stage", autospec=True, side_effect=_flush_fails
    ):
        run = BuiltinOrchestrator(db_session).execute(ticket, _profile(), auto_approve=True)

    db_session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert "FOREIGN KEY constraint failed" in ticket.blocking_issues
    assert run.status is not OrchestrationRunStatus.RUNNING
