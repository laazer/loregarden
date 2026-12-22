"""Every ticket currently over a write-time size cap, as one detector.

The same function answers both questions a fix for a bad state has to answer
about the population: "how many are over the line today" (the count in the fix
coverage record) and "did one enter after the guard landed" (the
`tickets_are_created_under_the_size_caps` invariant). One detector rather than a
throwaway query plus a reconciler query, so the two numbers cannot drift apart.

Read-only. Repairing the existing population is lg-milestone-that-2251, this
ticket's dependent: only a person decides what a too-large ticket splits into,
and an automatic repair would truncate a description or delete criteria. That is
why the invariant is report-only.

`entered_at` is `created_at`, and that is a disclosed trade rather than an
oversight. `models/domain/tables.py` carries `revision: int` and no
ticket-content history, so this sees current size and never growth. `updated_at`
moves on exactly the shrinking and no-op edits the guard keeps legal, so most of
the 78 tickets that were already over the criteria cap would read as fresh
re-entry and escalate a false guard-failure bug every reconcile pass.
`created_at` under-reports an old ticket grown tomorrow, and reports correctly
the case `DEFECT` + `since` exists for: a ticket *created* over a cap after the
guard landed, i.e. a writer that walked around the create-path guard.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.acceptance_criteria import MAX_ACCEPTANCE_CRITERIA, load_criteria
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.tickets.ticket_growth_guard import MAX_DESCRIPTION_CHARS
from sqlmodel import Session, col, select


def _reasons(ticket: Ticket) -> list[str]:
    """Each write cap this ticket is over, and by how much."""
    over: list[str] = []
    criteria = len(load_criteria(ticket.acceptance_criteria_json))
    if criteria > MAX_ACCEPTANCE_CRITERIA:
        over.append(
            f"{criteria} acceptance criteria, {criteria - MAX_ACCEPTANCE_CRITERIA} over the "
            f"cap of {MAX_ACCEPTANCE_CRITERIA}"
        )
    chars = len(ticket.description or "")
    if chars > MAX_DESCRIPTION_CHARS:
        over.append(
            f"a {chars:,}-character description, {chars - MAX_DESCRIPTION_CHARS:,} over the "
            f"cap of {MAX_DESCRIPTION_CHARS:,}"
        )
    return over


def tickets_over_a_write_cap(session: Session) -> list[Violation]:
    """One violation per ticket over a write cap, naming which cap and by how much.

    A ticket over both caps is **one** violation naming both: one row in the bad
    state is one thing for a person to deal with, however many ways it is over.
    At the cap is not over it — 358 live tickets sit at exactly 12 criteria.

    Only open tickets count: the remedy is a person splitting the ticket, and
    nobody splits finished work, so a done ticket over a cap is history that
    would keep its escalation bug open forever (58 of 93 were, 2026-12-22).
    """
    violations: list[Violation] = []
    open_tickets = select(Ticket).where(col(Ticket.state).not_in(list(CLOSED_TICKET_STATES)))
    for ticket in session.exec(open_tickets).all():
        over = _reasons(ticket)
        if not over:
            continue
        label = ticket.external_id or ticket.id
        violations.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=ticket.created_at,
                detail=f"{label} holds " + " and ".join(over),
            )
        )
    return violations


TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS = Invariant(
    name="tickets_are_created_under_the_size_caps",
    ticket="lg-milestone-that-2250",
    statement="no ticket is created over a write-time size cap",
    detect=tickets_over_a_write_cap,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 5),
    prevented_by=(
        "server/tests/test_ticket_size_guard.py"
        "::test_every_ticket_content_writer_is_a_guarded_seam_or_a_named_exception"
    ),
    unrepaired_action=(
        "Split the ticket the finding names: file a sibling under the same parent with "
        "loregarden_create_ticket and depends_on set to it, move the overflowing criteria or "
        "description text onto the sibling, then shorten this one. Never truncated "
        "automatically — only a person decides what a too-large ticket splits into, which is "
        "why this invariant reports rather than repairs; lg-milestone-that-2251 carries the "
        "existing population."
    ),
)
