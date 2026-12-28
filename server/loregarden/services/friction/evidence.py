"""One loop's individual evidence records, fetched when its row is expanded.

Never part of the plan payload: the plan is polled every 30 seconds and the
largest initiative's subtree already holds 14,511 artifacts, so the roll-up
carries counts and this read carries rows.

Scoped EXACTLY as `evidence_count` is — through `plan_graph_ticket_ids`, the
same function the roll-up uses — so `len(evidence)` equals that loop's
`evidence_count` in the same plan payload. That equality is the only thing that
catches a count which lies, and it can only hold if there is one definition of
"under this initiative" rather than two.

A `loop_key` with no evidence under this initiative is a 404, not an empty 200:
an empty list would read as "this loop has no evidence" for a loop that is
merely not under this initiative — a different answer to a different question,
rendered identically.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain import Ticket
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.models.domain.initiative_schemas import (
    FrictionEvidenceList,
    FrictionEvidenceRecord,
)
from loregarden.services.friction.rollup import plan_graph_ticket_ids
from sqlmodel import Session, col, select


def evidence_for_loop(
    session: Session, initiative: Ticket, loop_key: str, *, now: datetime
) -> FrictionEvidenceList | None:
    """That loop's filings under this initiative, newest first. None means 404.

    Ordered by `created_at` descending, ties by `ticket_external_id` ascending.
    The tie-break is not decoration: several filings of one loop inside the same
    clock tick is the ordinary case for a scripted run, and without it the
    disclosure reshuffles between two expansions of the same row.
    """
    loop = session.exec(select(FrictionLoop).where(FrictionLoop.loop_key == loop_key)).first()
    if loop is None:
        return None
    ticket_ids = plan_graph_ticket_ids(session, initiative, now=now)
    if not ticket_ids:
        return None
    rows = list(
        session.exec(
            select(FrictionEvidence, Ticket)
            .join(Ticket, col(FrictionEvidence.ticket_id) == col(Ticket.id))
            .where(FrictionEvidence.loop_id == loop.id)
            .where(col(FrictionEvidence.ticket_id).in_(ticket_ids))
        ).all()
    )
    if not rows:
        return None
    records = [
        FrictionEvidenceRecord(
            ticket_id=ticket.id,
            ticket_external_id=ticket.external_id or ticket.id,
            ticket_title=ticket.title,
            run_id=row.run_id,
            what_was_manual=row.what_was_manual,
            should_the_system_have_handled_it=row.should_the_system_have_handled_it,
            disagreement=row.disagreement,
            created_at=row.created_at,
        )
        for row, ticket in rows
    ]
    records.sort(key=lambda record: (-record.created_at.timestamp(), record.ticket_external_id))
    return FrictionEvidenceList(loop_key=loop.loop_key, loop=loop.loop, evidence=records)
