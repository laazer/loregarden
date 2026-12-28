"""A defect seen again, recorded on the ticket it was first filed as.

The filing check (`finding_intake`) refuses a finding that reads like an open
ticket, and the filer, if it is the same defect, records it here instead. A
sighting is evidence the defect is real and recurring, so it raises the
ticket's priority: seen twice, at least `SEEN_TWICE_PRIORITY`; seen three or
more times, `SEEN_OFTEN_PRIORITY`. A priority someone already set higher stays.
"""

from __future__ import annotations

from loregarden.models.domain import (
    AgentRun,
    FindingOccurrence,
    FindingOccurrenceView,
    Ticket,
    UpdateTicketRequest,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.orchestration import OrchestrationService
from sqlmodel import Session, col, func, select

SEEN_TWICE_PRIORITY = 2
SEEN_OFTEN_PRIORITY = 1
SEEN_OFTEN = 3


def sightings(session: Session, ticket: Ticket) -> int:
    """How many times this defect has been seen: its filing, and each occurrence since."""
    recorded = session.exec(
        select(func.count())
        .select_from(FindingOccurrence)
        .where(FindingOccurrence.ticket_id == ticket.id)
    ).one()
    return 1 + recorded


def _priority_for(seen: int) -> int | None:
    if seen >= SEEN_OFTEN:
        return SEEN_OFTEN_PRIORITY
    if seen == 2:
        return SEEN_TWICE_PRIORITY
    return None


def record_occurrence(
    session: Session, ticket: Ticket, *, run: AgentRun | None, evidence: str, recorded_by: str
) -> FindingOccurrence:
    """Record one more sighting of ``ticket``'s defect, and raise its priority. Commits.

    Refused for a closed ticket: a defect seen again after its ticket was done
    is a regression, and a regression is filed as its own finding.
    """
    if not evidence.strip():
        raise ValueError("evidence is required: say what you saw, and where, this time.")
    if ticket.state in CLOSED_TICKET_STATES:
        raise ValueError(
            f"{ticket.external_id} is {ticket.state.value}. A defect seen again after its "
            "ticket closed is a regression: file it as a new finding that names "
            f"{ticket.external_id}."
        )
    row = FindingOccurrence(
        ticket_id=ticket.id,
        agent_run_id=run.id if run else None,
        source_ticket_id=run.ticket_id if run else None,
        evidence=evidence.strip(),
        recorded_by=recorded_by,
    )
    session.add(row)
    session.flush()
    raised = _priority_for(sightings(session, ticket))
    if raised is not None and raised < ticket.priority:
        OrchestrationService(session).update_ticket_manual(
            ticket, UpdateTicketRequest(priority=raised)
        )
    session.commit()
    session.refresh(row)
    return row


def occurrence_views(session: Session, ticket: Ticket) -> list[FindingOccurrenceView]:
    """This ticket's recorded sightings, oldest first, for its detail payload."""
    rows = session.exec(
        select(FindingOccurrence)
        .where(FindingOccurrence.ticket_id == ticket.id)
        .order_by(FindingOccurrence.recorded_at)
    ).all()
    sources = {
        t.id: t.external_id
        for t in session.exec(
            select(Ticket).where(
                col(Ticket.id).in_({r.source_ticket_id for r in rows if r.source_ticket_id})
            )
        ).all()
    }
    return [
        FindingOccurrenceView(
            evidence=r.evidence,
            seen_on=sources.get(r.source_ticket_id or "", ""),
            recorded_by=r.recorded_by,
            recorded_at=r.recorded_at,
        )
        for r in rows
    ]
