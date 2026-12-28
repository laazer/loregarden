"""Wrong results as operations: filing one record.

The args model IS `WrongResultRecord`, subclassed to add the ticket and the run,
so every refusal the shape rules make (`services.wrong_result.schemas`) is made
on write, on every transport, rather than restated here. Nothing is copied
across either: a field added to the record and missed by the tool would be
unfilable, and this shape makes that impossible rather than merely unlikely.

REST is unavailable WITH A REASON, not by omission: filing is something an agent
does from inside a run that found the defect, and the surface that READS the
roll-up is read-only by design, so an operator write path would be a second way
in that no criterion asks for — and a write control on that panel would put the
"recording one never reopens the ticket" prohibition at risk.

There is no read operation beside this one. The roll-up rides the initiative
plan payload both transports already return, so a second read tool would be a
second answer to "what does this initiative look like", and the two would drift.

A valid call writes one `wrong_results` row on the first filing of a key, or
advances one on a later filing, and leaves the `tickets` row count, the ticket's
state, its revision, its stage key and every `CriterionSettlement` row for it
exactly as it found them.
"""

from __future__ import annotations

from typing import Any

from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.wrong_result import WrongResultRecord, record_wrong_result
from sqlmodel import Session


class Call(WrongResultRecord):
    """The record, plus the ticket and run it was filed from."""

    ticket_id: str
    """Ticket UUID or external id — the ticket whose completed work was wrong.
    Named, never created, never moved and never reopened."""
    run_id: str = ""
    """The run that filed it. Stored as given: a filing from a chat turn, or
    from a stage whose run row is not written yet, is not refused."""


def _record(session: Session, call: Call, caller: Caller) -> dict[str, Any]:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=call.ticket_id)
    # `Call` IS a `WrongResultRecord`, so the validated call is the record:
    # there is nothing to copy across, and no field can be added to the record
    # and missed by the tool.
    return record_wrong_result(session, call, ticket=ticket, run_id=call.run_id or caller.run_id)


WRONG_RESULT_OPERATIONS = (
    Operation(
        id=OperationId.WRONG_RESULT_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        unavailable_on={
            Transport.REST: (
                "Filed by an agent from inside a run that found the defect; the plan page's "
                "Outcome tab is read-only by design, so there is no operator write path and no "
                "draft for an error notice to preserve — and a write control there would put "
                "the prohibition that a filing never reopens the ticket at risk."
            ),
        },
    ),
)
