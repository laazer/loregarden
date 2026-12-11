"""Invariants over dependency edges: holds released once met, and no wait that can
never be met.

`invariant_registry` lists them in `INVARIANTS`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket
from loregarden.services.dependency_release import releasable_tickets, release_tickets
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.tickets.ticket_dependencies import (
    ancestor_waits,
    drop_ancestor_waits,
    wait_loops,
)
from sqlmodel import Session


def _tickets(session: Session, violations: Sequence[Violation]) -> list[Ticket]:
    tickets = (session.get(Ticket, v.subject_id) for v in violations)
    return [ticket for ticket in tickets if ticket is not None]


def _releasable(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=None,
            detail=f"{ticket.external_id} ({ticket.state.value}) waits on nothing unmet",
        )
        for ticket in releasable_tickets(session)
    ]


def _release(session: Session, violations: Sequence[Violation]) -> int:
    return len(release_tickets(session, _tickets(session, violations)))


HELD_TICKETS_RESUME = Invariant(
    name="held_tickets_resume_when_their_prerequisites_land",
    ticket="lg-milestone-that-1315",
    statement=(
        "no ticket held or parked on prerequisites stays waiting once every one of them "
        "is done and landed"
    ),
    detect=_releasable,
    repair=_release,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 10, 21),
    expected_because=(
        "a prerequisite landing is the event the hold waits for; nothing resumes the held "
        "ticket at that moment, so every release starts here"
    ),
)


def _ancestor_waits(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.edge.id,
            ticket_id=item.dependent.id,
            entered_at=item.edge.created_at,
            detail=(f"{item.dependent.external_id} waits on ancestor {item.ancestor.external_id}"),
        )
        for item in ancestor_waits(session)
    ]


def _drop_ancestor_waits(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return drop_ancestor_waits(
        session, [item for item in ancestor_waits(session) if item.edge.id in wanted]
    )


NO_TICKET_DEPENDS_ON_AN_ANCESTOR = Invariant(
    name="no_ticket_depends_on_an_ancestor",
    ticket="lg-milestone-that-1604",
    statement=(
        "no ticket waits on its parent or any further ancestor; a parent is done only "
        "when its children are, so that edge deadlocks both"
    ),
    detect=_ancestor_waits,
    repair=_drop_ancestor_waits,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 26),
    prevented_by=("server/tests/test_ticket_dependencies.py::test_add_dependency_rejects_a_parent"),
)


def _wait_loops(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=loop.edge.id,
            ticket_id=loop.edge.ticket_id,
            entered_at=loop.edge.created_at,
            detail=f"a loop of waits nothing in can start: {' → '.join(loop.path)} → back",
        )
        for loop in wait_loops(session)
    ]


NO_WAIT_LOOP_THROUGH_A_PARENT = Invariant(
    name="no_wait_loop_through_a_parent",
    ticket="lg-milestone-that-1604",
    statement=(
        "no dependency edge closes a loop of waits, counting a parent's wait for its "
        "children as a wait"
    ),
    detect=_wait_loops,
    # Report-only: which edge in the loop is wrong is a planning decision.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_ticket_dependencies.py"
        "::test_no_writer_closes_a_wait_loop_through_a_parent"
    ),
    unrepaired_action=(
        "Remove the edge in the loop that does not reflect a real order "
        "(loregarden_unlink_dependency), or move the ticket out from under its parent."
    ),
)
