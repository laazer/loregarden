"""A block reason is stored as text, never as a terminal's colour codes.

`blocking_issues` is read on the board, in the workflow pane, in a parent's
rollup ("Blocked under it: …") and in the context fed back to agents. None of
those is a terminal, so an escape sequence there is noise: lmkr-execution-
leaves-91 stored lefthook's 24-bit gradient banner, one `ESC[38;2;…m` per
box-drawing character, and the rollup repeated it into init-tinkercg-build-1
and lmkr-execution-leaves-10 (lg-tickets-reach-2982).

Registered on the mapper rather than at the writers, as `workflow_pin_guard`
is: some thirty modules write `blocking_issues`, and a new one inherits this
instead of remembering it. `tests/test_block_text_guard.py` keeps the census of
those modules and feeds the reachable writers an escape-laden reason.

**Why not an attribute `set` listener.** SQLModel's `__setattr__` hands the
value to SQLAlchemy and then to Pydantic, and Pydantic writes the raw value
back over the one the listener returned, so the listener's answer never
reached the row. `before_insert`/`before_update` run on the value the flush is
about to write, whichever path assigned it.

A ticket updated for any reason has its reason stripped too, so a row from
before this landed is repaired the first time anything touches it; the
`block_reasons_carry_no_terminal_codes` invariant repairs the rest.
"""

from __future__ import annotations

from loregarden.core.terminal_text import strip_ansi
from loregarden.models.domain import Ticket
from sqlalchemy import event
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapper

_ESCAPE = "\x1b"


def store_readable_reason(ticket: Ticket) -> None:
    """Drop the escape sequences from ``ticket``'s block reason, keeping its text."""
    if _ESCAPE in ticket.blocking_issues:
        ticket.blocking_issues = strip_ansi(ticket.blocking_issues)


# ceiling: raw SQL and bulk update() writes bypass mapper events, so a writer that skips the session stores escapes unstripped; holds for 0 such writers today (the census test refuses one) -- upgrade: a SQLite trigger on tickets, or route the writer through the ORM
@event.listens_for(Ticket, "before_insert")
def strip_on_insert(_mapper: Mapper[Ticket], _connection: Connection, target: Ticket) -> None:
    store_readable_reason(target)


@event.listens_for(Ticket, "before_update")
def strip_on_update(_mapper: Mapper[Ticket], _connection: Connection, target: Ticket) -> None:
    store_readable_reason(target)
