"""Invariant: a finished run leaves no approval card waiting for it.

Kept apart from `run_approvals` (the guard), which `run_failure` imports; the
invariant machinery reaches the orchestrator, so the guard must not import it
back. See `run_approvals` for why such a card can never be answered.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import AgentRun, Approval, ApprovalStatus, InvariantReentry
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.runs.run_approvals import (
    AGENT_WAITER_KINDS,
    RUN_ENDED,
    close_waiting_approvals,
)
from sqlmodel import Session, col, select


def _orphaned_cards(session: Session) -> list[Violation]:
    """Pending CLI cards whose run is final. Entered when the run finished."""
    rows = session.exec(
        select(Approval, AgentRun)
        .join(AgentRun, col(AgentRun.id) == col(Approval.run_id))
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(col(Approval.kind).in_(AGENT_WAITER_KINDS))
        .where(col(AgentRun.status).in_(TERMINAL_RUN_STATUSES))
    ).all()
    return [
        Violation(
            subject_id=approval.id,
            ticket_id=approval.ticket_id,
            entered_at=run.finished_at,
            detail=f"approval {approval.id} waits on run {run.run_code}, which is "
            f"{run.status.value}",
        )
        for approval, run in rows
    ]


def _close_orphaned_cards(session: Session, violations: Sequence[Violation]) -> int:
    """Close each card through the guard's own writer; it re-checks the card is pending."""
    run_ids = {
        approval.run_id
        for approval in (session.get(Approval, v.subject_id) for v in violations)
        if approval is not None and approval.run_id
    }
    closed = 0
    for run_id in run_ids:
        run = session.get(AgentRun, run_id)
        if run is not None and run.status in TERMINAL_RUN_STATUSES:
            closed += close_waiting_approvals(session, run_id, resolved_by=RUN_ENDED)
    session.commit()
    return closed


FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL = Invariant(
    name="finished_runs_leave_no_waiting_approval",
    ticket="lg-intervention-guards-3115",
    statement=(
        "no pending CLI permission or question card belongs to a run that has "
        "already succeeded, failed or been cancelled"
    ),
    detect=_orphaned_cards,
    repair=_close_orphaned_cards,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 9),
    prevented_by=(
        "server/tests/test_run_approvals.py"
        "::test_every_writer_of_a_final_run_status_closes_its_waiting_cards"
    ),
)
