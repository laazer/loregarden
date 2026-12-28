"""Drop friction loops that no evidence row names any more.

A leaf module, models only: the ticket delete (`tickets.ticket_rows`) calls it
inside its own transaction, and importing the invariant machinery from there
would close an import cycle. The invariant that catches a deleter that forgot
is `friction.orphans`.
"""

from __future__ import annotations

from collections.abc import Iterable

from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from sqlalchemy import delete, exists
from sqlmodel import Session, col


def has_no_evidence():
    return ~exists().where(col(FrictionEvidence.loop_id) == col(FrictionLoop.id))


def drop_loops_without_evidence(session: Session, loop_ids: Iterable[str]) -> int:
    """Delete those of ``loop_ids`` no evidence row names any more. Does not commit."""
    ids = list(set(loop_ids))
    if not ids:
        return 0
    result = session.connection().execute(
        delete(FrictionLoop).where(col(FrictionLoop.id).in_(ids)).where(has_no_evidence())
    )
    return result.rowcount or 0
