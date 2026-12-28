"""Recording a defect seen again on the open ticket it was filed as, as an operation.

`loregarden_create_ticket` refuses a run's finding that reads like an open
ticket (`services.finding_intake`) and names this as the way to record it when
it is the same defect. A call writes one `finding_occurrences` row, may raise the
ticket's priority, and creates no ticket.

REST is unavailable with a reason: an operator who sees a defect again edits the
ticket or files a new one, and no page offers this write.
"""

from __future__ import annotations

from typing import Any

from loregarden.services.agent_ticket_filing import filing_run
from loregarden.services.finding_occurrences import record_occurrence, sightings
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class Call(BaseModel):
    """One more sighting of a defect already filed as an open ticket."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    ticket_id: str
    """The open ticket already filed for this defect: its id or external id."""
    evidence: str
    """What you saw this time and where: the file, the test or the surface."""


def _record(session: Session, call: Call, caller: Caller) -> dict[str, Any]:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=call.ticket_id)
    run = filing_run(session, caller.run_id) if caller.orchestrated else None
    occurrence = record_occurrence(
        session,
        ticket,
        run=run,
        evidence=call.evidence,
        recorded_by=f"run:{run.id}" if run else "operator",
    )
    session.refresh(ticket)
    return {
        "ticket": ticket.external_id,
        "occurrence": occurrence.id,
        "times_seen": sightings(session, ticket),
        "priority": ticket.priority,
    }


FINDING_OCCURRENCE_OPERATIONS = (
    Operation(
        id=OperationId.FINDING_OCCURRENCE_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        unavailable_on={
            Transport.REST: (
                "Recorded by an agent whose finding the filing check matched to an open "
                "ticket; an operator who sees a defect again edits that ticket, and no page "
                "offers this write."
            ),
        },
    ),
)
