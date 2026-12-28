"""Invariant: no ticket's block reason holds a terminal escape code.

`db.block_text_guard` strips them whenever a ticket is flushed; this
catches a row that got past it (a raw-SQL or bulk write) and repairs the ones
from before it. 3 tickets on the live database held one when this landed
(lg-tickets-reach-2982): lmkr-execution-leaves-91, whose reason was lefthook's
colour-coded banner, and the two parents whose rollup repeated it,
init-tinkercg-build-1 and lmkr-execution-leaves-10.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.core.terminal_text import strip_ansi
from loregarden.db.block_text_guard import store_readable_reason
from loregarden.models.domain import InvariantReentry, Ticket
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_ESCAPE = "\x1b"


def _tickets_with_escapes(session: Session) -> list[Ticket]:
    return list(
        session.exec(select(Ticket).where(col(Ticket.blocking_issues).contains(_ESCAPE))).all()
    )


def block_reasons_with_terminal_codes(session: Session) -> list[Violation]:
    """Entered when the reason was last written, which is the ticket's last update."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id}'s block reason holds terminal escape codes: "
            f"{strip_ansi(ticket.blocking_issues)[:120]}",
        )
        for ticket in _tickets_with_escapes(session)
    ]


def strip_block_reason_codes(session: Session, violations: Sequence[Violation]) -> int:
    """Store each reason's text without its escape codes, keeping every word."""
    wanted = {violation.subject_id for violation in violations}
    repaired = [ticket for ticket in _tickets_with_escapes(session) if ticket.id in wanted]
    for ticket in repaired:
        store_readable_reason(ticket)
        session.add(ticket)
    if repaired:
        session.commit()
        logger.warning(
            "Stripped terminal escape codes from the block reason of %d ticket(s): %s",
            len(repaired),
            ", ".join(ticket.external_id for ticket in repaired[:20]),
        )
    return len(repaired)


BLOCK_REASONS_CARRY_NO_TERMINAL_CODES = Invariant(
    name="block_reasons_carry_no_terminal_codes",
    ticket="lg-tickets-reach-2982",
    statement="no ticket's blocking_issues holds an ANSI escape sequence",
    detect=block_reasons_with_terminal_codes,
    repair=strip_block_reason_codes,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 4),
    prevented_by=(
        "server/tests/test_block_text_guard.py"
        "::test_every_reachable_writer_stores_the_reason_without_escape_codes"
    ),
)
