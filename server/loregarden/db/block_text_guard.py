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

**A reason must name its cause** (lg-tickets-reach-2976). A writer that stores
only the pointer to the Timeline tab ("Stage 'triage' hit a blocking issue —
see the Timeline tab") is refused with `CauselessBlockReason`: six tickets
blocked on a usage limit said nothing more for two months, and the operator had
to open each one to learn the provider had said when it would reset. Refused,
not rewritten, because the guard cannot know the cause; the writer can. Only a
change to the words is checked, so a row from before this guard still loads,
updates and has its escapes stripped; `block_reasons_name_a_cause` rebuilds
those from their error artifacts.
"""

from __future__ import annotations

from loregarden.core.terminal_text import strip_ansi
from loregarden.models.domain import Ticket
from loregarden.models.domain.block_kinds import names_a_cause
from sqlalchemy import event, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapper

_ESCAPE = "\x1b"


class CauselessBlockReason(ValueError):
    """A writer stored a block reason that only points at the Timeline tab."""


def store_readable_reason(ticket: Ticket) -> None:
    """Drop the escape sequences from ``ticket``'s block reason, keeping its text."""
    if _ESCAPE in ticket.blocking_issues:
        ticket.blocking_issues = strip_ansi(ticket.blocking_issues)


def refuse_a_reason_with_no_cause(ticket: Ticket, previous: str) -> None:
    """Raise when the reason's words changed to ones that name no cause.

    ``previous`` is the stored reason before this write. A reason equal to it
    once escapes are stripped is the strip itself on a row from before this
    guard, not a writer's new reason, and is let through.
    """
    reason = ticket.blocking_issues
    if not reason or names_a_cause(reason) or reason == strip_ansi(previous):
        return
    raise CauselessBlockReason(
        f"{ticket.external_id}: a block reason must say what blocked it, not only where "
        f"to look; got {reason[:200]!r}. Pass the failure's own words (they are cut to "
        "fit and the rest goes to the Timeline tab)."
    )


def _previous_reason(ticket: Ticket) -> str:
    """The reason as stored, or "" when a writer assigned one over a value never loaded.

    After a commit the attribute is expired, and assigning it records no old
    value; that is a writer's new reason, and is checked like one.
    """
    history = inspect(ticket).attrs.blocking_issues.history
    if not history.has_changes():
        return ticket.blocking_issues
    return str(history.deleted[0]) if history.deleted else ""


# ceiling: raw SQL and bulk update() writes bypass mapper events, so a writer that skips the session stores escapes unstripped; holds for 0 such writers today (the census test refuses one) -- upgrade: a SQLite trigger on tickets, or route the writer through the ORM
@event.listens_for(Ticket, "before_insert")
def strip_on_insert(_mapper: Mapper[Ticket], _connection: Connection, target: Ticket) -> None:
    store_readable_reason(target)
    refuse_a_reason_with_no_cause(target, previous="")


@event.listens_for(Ticket, "before_update")
def strip_on_update(_mapper: Mapper[Ticket], _connection: Connection, target: Ticket) -> None:
    previous = _previous_reason(target)
    store_readable_reason(target)
    refuse_a_reason_with_no_cause(target, previous)
