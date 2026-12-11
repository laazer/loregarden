"""Invariant: no ticket stays blocked on a report a requeue superseded.

A requeue is a person's decision that the stage runs again, so the report of a
run that started before it is no longer a claim, and a requeue of an earlier
stage supersedes the later stages it resets (`requeue.live_stage_run`).
`complete_stage` read the stage's newest run with no cutoff, and an
orchestrator's pass on blob-sprite-studio-227 (2026-12-04) derived the old
`report:blocked` and re-blocked the ticket the operator had just unblocked.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import AgentRun, InvariantReentry, Ticket, TicketState
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.requeue import live_stage_run
from loregarden.services.stages.stage_verdict import REPORT_CLAIM_PREFIX
from sqlmodel import Session, col, select


def _has_a_run(session: Session, ticket: Ticket) -> bool:
    return (
        session.exec(
            select(AgentRun.id)
            .where(AgentRun.ticket_id == ticket.id)
            .where(AgentRun.stage_key == ticket.workflow_stage_key)
            .limit(1)
        ).first()
        is not None
    )


def blocked_on_a_superseded_report(session: Session) -> list[Violation]:
    """Blocked tickets naming a report claim whose stage's newest run a requeue superseded.

    `entered_at` is the ticket's `updated_at`: the block has no timestamp of its own.
    """
    blocked = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(col(Ticket.blocking_issues).contains(REPORT_CLAIM_PREFIX))
    ).all()
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} on '{ticket.workflow_stage_key}' is blocked on a "
            f"report from a run a later requeue superseded: {ticket.blocking_issues}",
        )
        for ticket in blocked
        if ticket.workflow_stage_key
        and _has_a_run(session, ticket)
        and live_stage_run(session, ticket, ticket.workflow_stage_key) is None
    ]


REQUEUES_SUPERSEDE_EARLIER_REPORTS = Invariant(
    name="requeues_supersede_earlier_reports",
    ticket="blob-sprite-studio-227",
    statement=(
        "no ticket is blocked on a stage report from a run that started before a requeue "
        "of that stage or an earlier one"
    ),
    detect=blocked_on_a_superseded_report,
    # Report-only: the right next step is the requeue's (run the stage again),
    # and whether to spend that run is the operator's call.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 4),
    prevented_by=(
        "server/tests/test_stage_verdict_writers.py"
        "::test_a_requeue_supersedes_a_blocked_report_from_before_it"
    ),
    unrepaired_action=(
        "The block stands on a report the requeue already cleared. Requeue the stage again "
        "and resume its drive"
    ),
)
