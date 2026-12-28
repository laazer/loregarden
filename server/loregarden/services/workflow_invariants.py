"""Invariants over a ticket's stage map: what a stage reads against what is behind it.

`invariant_registry` lists them in `INVARIANTS`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import date

from loregarden.db.closed_workflow_guard import CLOSED_WITH_TICKET
from loregarden.models.domain import (
    InvariantReentry,
    Ticket,
    TicketState,
    WorkflowInstance,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.closed_workflow_sweep import close_workflows, open_workflows
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.parked_stage_resume import rerun_unasked_awaits, resume_stranded_stages
from loregarden.services.runs.run_service import settle_stranded_stages
from loregarden.services.stages.stage_liveness import stranded_running_tickets
from loregarden.services.tickets.ticket_state_service import derive
from loregarden.services.unasked_awaits import unasked_awaits
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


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


#: How the guard's note on a stage it closed with a WONT_DO ticket begins. The
#: state is in the note, so this tells a waived ticket's stages from the ones
#: the same guard closed with a ticket somebody finished.
_WAIVED_WITH_TICKET = f"{CLOSED_WITH_TICKET} ({TicketState.WONT_DO.value})"


def _carries_the_waived_note(stages_json: str) -> bool:
    return any(
        str(row.get("note", "")).startswith(_WAIVED_WITH_TICKET)
        for row in json.loads(stages_json or "[]")
    )


def _waived_tickets_reading_otherwise(session: Session) -> list[Ticket]:
    """Tickets the guard closed WONT_DO whose state says something else.

    Keyed on the guard's own record of WHY the stages closed, never on the shape
    the waiving leaves behind. `all required resolved and none DONE` matched 584
    rows on the live database — 139 with work on main and 46 aggregator parents
    correctly DONE — and that shape is reached by at least two histories without
    the row saying which, so a repair over it waives delivered work, which is
    worse than the state it repairs (finding 12ee00f2, 2026-12-12).

    The note alone is not the record, which is why the ticket must also be
    closed. `set_stage_status` now reserves the prefix, so no new note can be
    planted — but a reader must not stand on the writer alone: the guard writes
    the note only *while closing a ticket*, so an open ticket carrying one did
    not get it from the guard whatever wrote it, and reporting such a row would
    have the DEFECT repair waive live work on the reconcile timer.
    """
    rows = session.exec(
        select(Ticket, WorkflowInstance)
        .join(WorkflowInstance, onclause=col(WorkflowInstance.ticket_id) == col(Ticket.id))
        .where(col(Ticket.state) != TicketState.WONT_DO)
        .where(col(Ticket.state).in_(CLOSED_TICKET_STATES))
        .where(col(WorkflowInstance.stages_json).contains(_WAIVED_WITH_TICKET))
    ).all()
    found: dict[str, Ticket] = {}
    for ticket, instance in rows:
        if (
            # An operator's decision, or a person's: `derive` refuses both, so a
            # detector reporting them would never converge.
            ticket.state_locked
            or ticket.state is TicketState.PARKED
            # Delivered work. Truthiness, as `initiative_done_ledger` buckets on:
            # both columns are '' and never NULL over the live database, so a
            # filter on NULL reports zero over a database holding hundreds.
            or ticket.landed_sha
            or ticket.on_base_sha
            or not _carries_the_waived_note(instance.stages_json)
        ):
            continue
        found[ticket.id] = ticket
    return list(found.values())


def _waived_read_otherwise(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's close: the state under repair is a closed one."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.resolved_at or ticket.updated_at,
            detail=f"{ticket.external_id} reads {ticket.state.value} with its stages closed "
            "as waived with the ticket, and no landing behind it",
        )
        for ticket in _waived_tickets_reading_otherwise(session)
    ]


def _waive_them(session: Session, violations: Sequence[Violation]) -> int:
    """Through `derive`, so the refusals it owns (locked, parked) still hold."""
    wanted = {v.subject_id for v in violations}
    repaired = [
        ticket
        for ticket in _waived_tickets_reading_otherwise(session)
        if ticket.id in wanted and derive(ticket, TicketState.WONT_DO, actor="reconciler")
    ]
    for ticket in repaired:
        session.add(ticket)
    if repaired:
        session.commit()
        logger.warning(
            "Put %d waived ticket(s) back to wont_do: %s",
            len(repaired),
            ", ".join(ticket.external_id for ticket in repaired[:20]),
        )
    return len(repaired)


WAIVED_TICKETS_READ_WONT_DO = Invariant(
    name="waived_tickets_read_wont_do",
    ticket="lg-carry-product-3275",
    statement=(
        "no ticket whose stages were closed as waived with it reads a state other than "
        "wont_do, unless an operator decided that state or its work was delivered"
    ),
    detect=_waived_read_otherwise,
    repair=_waive_them,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 15),
    prevented_by=(
        "server/tests/test_closed_workflow_guard.py"
        "::test_every_writer_that_closes_a_ticket_wont_do_leaves_it_deriving_wont_do"
    ),
)
