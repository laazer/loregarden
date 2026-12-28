"""Invariant: a closed ticket's orchestration does not stay active (lg-carry-product-3347).

lg-carry-product-820, 2026-12-15: `orch_f0c3fd` finished the workflow at 02:31
and closed the ticket `done`. A second builtin run, `orch_466d88`, had been
dispatched at 02:08 while the first was blocked, and its driver was gone. With
the ticket already closed nothing it could do would move anything, but nothing
ended it either: it read RUNNING for 59 minutes, holding the initiative
autopilot's only lane, until the lease sweep failed it at 03:30 — recording a
failure against a ticket that had succeeded. The same shape held the lane twice
before on lg-carry-product-831.

A ticket closes through the driver's own loop most of the time, and that loop
completes its run on the next turn. It also closes from outside one: a landing
called from chat, `finalize_workflow` over MCP, a person closing it by hand, or
a second run left over from a retry. Then the run has nothing left to drive.

The repair is `complete_orchestration` SUCCEEDED — the work is done and the
ticket says so — which releases the lane the way a normal finish does. It is
never the state a run is in for a reason, so there is nothing to wait for
beyond `CLOSE_GRACE`, which only keeps this off the back of a driver that is
closing its own run in the same breath.

EXPECTED, not DEFECT: closing a ticket outside its driver's loop is a
supported operation, and repairing the run it leaves behind is the guard.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    InvariantReentry,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long after the close a run may still be active. A driver that closes its
#: own ticket completes its run in the same loop turn, so this only avoids
#: racing it; past it, nothing is coming.
CLOSE_GRACE = timedelta(minutes=2)

CLOSED_TICKET_MESSAGE = (
    "Its ticket closed outside this run's driver; the run is finished so its lane is free"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _closed_at(ticket: Ticket, run: OrchestrationRun) -> datetime:
    """When the ticket closed, as far as the record can say."""
    return as_utc(ticket.resolved_at or ticket.updated_at or run.created_at)


def _stranded(session: Session) -> list[tuple[OrchestrationRun, Ticket]]:
    rows = session.exec(
        select(OrchestrationRun, Ticket)
        .join(Ticket, col(Ticket.id) == OrchestrationRun.ticket_id)
        .where(col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES))
        .where(col(Ticket.state).in_(CLOSED_TICKET_STATES))
    ).all()
    return [
        (run, ticket) for run, ticket in rows if _closed_at(ticket, run) <= _now() - CLOSE_GRACE
    ]


def orchestrations_outlive_no_closed_ticket(session: Session) -> list[Violation]:
    """Entered when the ticket closed: the moment the run had nothing left to drive."""
    return [
        Violation(
            subject_id=run.id,
            ticket_id=ticket.id,
            entered_at=_closed_at(ticket, run),
            detail=(
                f"{run.run_code} is {run.status.value} on '{run.current_stage_key}' while "
                f"{ticket.external_id} is {ticket.state.value}"
            ),
        )
        for run, ticket in _stranded(session)
    ]


def finish_runs_over_closed_tickets(session: Session, violations: Sequence[Violation]) -> int:
    """Complete each stranded run, which releases the lane it holds."""
    wanted = {v.subject_id for v in violations}
    callbacks = OrchestrationCallbackService(session)
    finished: list[str] = []
    for run, ticket in _stranded(session):
        if run.id not in wanted:
            continue
        callbacks.complete_orchestration(
            run,
            ticket,
            status=OrchestrationRunStatus.SUCCEEDED,
            message=CLOSED_TICKET_MESSAGE,
        )
        finished.append(run.run_code)
    if finished:
        logger.warning(
            "Finished %d orchestration(s) left active over a closed ticket: %s",
            len(finished),
            ", ".join(finished),
        )
    return len(finished)


ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET = Invariant(
    name="orchestrations_outlive_no_closed_ticket",
    ticket="lg-carry-product-3347",
    statement="no orchestration stays active once its ticket has closed",
    detect=orchestrations_outlive_no_closed_ticket,
    repair=finish_runs_over_closed_tickets,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 15),
    expected_because=(
        "a ticket closes from outside its driver's loop — a landing called from chat, a "
        "finalize over MCP, a person closing it by hand — and the run it leaves has nothing "
        "to drive"
    ),
)
