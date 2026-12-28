"""Wake a parked ticket when what it waits for arrives (lg-living-map-3461).

A wait says what a parked ticket waits for (`ticket_waits`). Two kinds clear by
themselves, and this sweep notices them on every reconcile pass:

- **date** — its wake date has come: a bare date once that day has begun
  where the operator is (`operator_clock`), a date-time once its instant has
  passed. The wait is settled `woken`.
  A pull request wait given a date wakes on it the same way, merged or not.
- **ticket** — the ticket it waits for is done. The wait is settled `reached`.

Either way the ticket goes back to the backlog with its state handed back to
the workflow, and a decision on its history rail says what woke it and why it
waited. Waking starts nothing: whatever picks up ready work finds it there.
A person or an external party never clears by itself, so those kinds are left,
except a pull request, which `awaited_pull_requests` asks GitHub about.

One row at a time, each in its own transaction: a row that cannot be woken is
logged at warning with its ticket and rolled back, and the sweep moves on.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import OrchestratorDecision, Ticket, TicketState, utcnow
from loregarden.models.domain.enums import comparable_utc
from loregarden.models.domain.wait_tables import TicketWait, WaitKind, WaitSettlement
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_waits import wake_has_arrived
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

WAKE_ACTOR = "wake"


@dataclass(frozen=True)
class _Due:
    """An open wait whose condition has arrived, and how it is settled."""

    wait_id: str
    ticket_id: str
    how: WaitSettlement
    decision: OrchestratorDecision


def _open_waits_on_parked(session: Session, kind: WaitKind) -> list[TicketWait]:
    return list(
        session.exec(
            select(TicketWait)
            .join(Ticket, col(Ticket.id) == col(TicketWait.ticket_id))
            .where(
                col(TicketWait.settled_at).is_(None),
                TicketWait.kind == kind,
                Ticket.state == TicketState.PARKED,
            )
        ).all()
    )


def due_waits(session: Session, *, now: datetime | None = None) -> list[_Due]:
    """Every open wait on a parked ticket whose condition has arrived."""
    moment = comparable_utc(now or utcnow())
    due = [
        _Due(w.id, w.ticket_id, WaitSettlement.WOKEN, OrchestratorDecision.WOKE_ON_DATE)
        for w in (
            *_open_waits_on_parked(session, WaitKind.DATE),
            *(w for w in _open_waits_on_parked(session, WaitKind.EXTERNAL) if w.waits_for_pr),
        )
        if w.wake_at is not None and wake_has_arrived(w.wake_at, moment)
    ]
    for wait in _open_waits_on_parked(session, WaitKind.TICKET):
        awaited = (
            session.get(Ticket, wait.waits_for_ticket_id) if wait.waits_for_ticket_id else None
        )
        if awaited is not None and awaited.state is TicketState.DONE:
            due.append(
                _Due(
                    wait.id,
                    wait.ticket_id,
                    WaitSettlement.REACHED,
                    OrchestratorDecision.WOKE_ON_AWAITED_TICKET,
                )
            )
    return due


class WaitNotOpen(LookupError):
    """The wait is settled, gone, or its ticket is no longer parked: nothing to wake."""


def wake_wait(
    session: Session,
    wait_id: str,
    *,
    how: WaitSettlement,
    decision: OrchestratorDecision,
    actor: str,
) -> Ticket:
    """Wake the ticket an open wait holds, settle the wait ``how``, and commit.

    The one door both the sweep and a person's "wake now" go through, so the
    two leave the same record: the ticket in the backlog with its state handed
    back to the workflow, and a decision naming what it waited for. Nothing is
    started.
    """
    wait = session.get(TicketWait, wait_id)
    ticket = session.get(Ticket, wait.ticket_id) if wait is not None else None
    if wait is None or ticket is None or wait.settled_at is not None:
        raise WaitNotOpen(f"wait {wait_id} is not open")
    if ticket.state is not TicketState.PARKED:
        raise WaitNotOpen(f"{ticket.external_id} is {ticket.state.value}, not parked")
    reason = wait.reason
    if decision is OrchestratorDecision.RELEASED_ON_PULL_REQUEST:
        reason += f" ({wait.waits_for_pr} merged)"
    choose(session, ticket, TicketState.BACKLOG, actor=actor, wait_settled=how)
    # Back to the workflow: a woken ticket is not one a person pinned.
    ticket.state_locked = False
    session.add(ticket)
    record_orchestrator_decision(
        session,
        ticket,
        decision=decision,
        stage_key=ticket.workflow_stage_key,
        reason=f"woke: {ticket.external_id} — {reason}",
        evidence={"wait_id": wait.id, "settled_how": how.value, "actor": actor},
    )
    session.commit()
    return ticket


def _wake(session: Session, due: _Due) -> str:
    """Wake one due ticket; its external id."""
    return wake_wait(
        session, due.wait_id, how=due.how, decision=due.decision, actor=WAKE_ACTOR
    ).external_id


def wake_due_waits(session: Session, *, now: datetime | None = None) -> list[str]:
    """Wake every parked ticket whose wait has come due. Returns the external ids woken."""
    woken: list[str] = []
    for due in due_waits(session, now=now):
        try:
            woken.append(_wake(session, due))
        except Exception:  # noqa: BLE001 — one bad row must not stop the rest; logged below
            session.rollback()
            logger.warning(
                "Wake sweep could not wake ticket %s (wait %s); skipped, retried next pass",
                due.ticket_id,
                due.wait_id,
                exc_info=True,
            )
    if woken:
        logger.warning("Woke %d parked ticket(s): %s", len(woken), ", ".join(woken))
    return woken
