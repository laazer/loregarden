"""Invariants over a ticket's stage map: what a stage reads against what is behind it.

`invariant_registry` lists them in `INVARIANTS`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    InvariantReentry,
)
from loregarden.services.closed_workflow_sweep import close_workflows, open_workflows
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.parked_stage_resume import rerun_unasked_awaits, resume_stranded_stages
from loregarden.services.runs.run_service import settle_stranded_stages
from loregarden.services.stages.stage_liveness import stranded_running_tickets
from loregarden.services.unasked_awaits import unasked_awaits
from sqlmodel import Session


def _stranded_running(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a stage row has no timestamp of its own."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} reads running at '{ticket.workflow_stage_key}' "
            "with no agent run, orchestration or fan-out behind it",
        )
        for ticket in stranded_running_tickets(session)
    ]


def _rerun_stranded(session: Session, violations: Sequence[Violation]) -> int:
    """Settle each as stranded (re-checked there), then re-run it on its retry budget.

    A stage past its budget, or one an outside harness or a person's stop owns,
    stays blocked with its settlement saying why.
    """
    settled = [
        ticket.id
        for violation in violations
        for ticket in settle_stranded_stages(session, ticket_id=violation.subject_id)
    ]
    if settled:
        resume_stranded_stages(session, ticket_ids=settled)
    return len(settled)


RUNNING_STAGES_HAVE_A_LIVE_RUN = Invariant(
    name="running_stages_have_a_live_run",
    ticket="lg-tickets-reach-2975",
    statement=(
        "no ticket's stage reads running without a live agent run, a live orchestration "
        "or an open fan-out behind it"
    ),
    detect=_stranded_running,
    repair=_rerun_stranded,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 5),
    prevented_by=(
        "server/tests/test_stage_liveness.py"
        "::test_every_writer_of_running_leaves_something_live_behind"
    ),
)


def _open_workflows(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.entered_at,
            detail=f"{item.ticket.external_id} is {item.ticket.state.value} with "
            f"{', '.join(item.open_stages) or 'its cursor'} open "
            f"('{item.ticket.workflow_stage_key}/{item.ticket.workflow_stage_status.value}')",
        )
        for item in open_workflows(session)
    ]


def _close_workflows(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return close_workflows(session, [w for w in open_workflows(session) if w.ticket.id in wanted])


CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS = Invariant(
    name="closed_tickets_have_closed_workflows",
    ticket="lg-workflow-integrity-1328",
    statement="no done or wont_do ticket has a stage pending, running, awaiting or blocked",
    detect=_open_workflows,
    repair=_close_workflows,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 20),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_leaves_a_closed_ticket_with_a_closed_workflow"
    ),
)


def _unasked_awaits(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a stage row has no timestamp of its own."""
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.ticket.updated_at,
            detail=f"{item.ticket.external_id} awaits a person at '{item.stage_key}' "
            "with no pending approval asking anyone",
        )
        for item in unasked_awaits(session)
    ]


def _rerun_unasked_awaits(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return rerun_unasked_awaits(
        session, [item for item in unasked_awaits(session) if item.ticket.id in wanted]
    )


AWAITING_STAGES_ARE_ASKED = Invariant(
    name="awaiting_stages_have_a_pending_approval",
    ticket="lg-workflow-integrity-1625",
    statement=(
        "no open ticket has a stage awaiting a person without a pending approval at that "
        "stage asking them"
    ),
    detect=_unasked_awaits,
    # Re-run, so the stage's own gate files the approval; blocked only when it
    # cannot be re-run (lg-tickets-reach-2975).
    repair=_rerun_unasked_awaits,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 27),
    prevented_by=(
        "server/tests/test_unasked_awaits.py"
        "::test_no_manual_writer_sets_awaiting_without_an_approval"
    ),
)
