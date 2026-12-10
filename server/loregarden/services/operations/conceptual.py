"""Setting and clearing a piece's conceptual flag, as one operation.

Clearing the flag is the recorded "resolved" moment (design 2.1 §2.1), so it is
a write with rules rather than a field edit — which is why it is not part of
`TICKET_UPDATE`'s patch: a PATCH that could set `is_conceptual` would let any
caller resolve a piece without the evidence, the baseline or the event.

The args are FLAT and deliberately not a discriminated union. The client does
not discriminate, by design: the server owns which combination is legal, and
`conceptual_transitions.set_conceptual` refuses the wrong one with a sentence
naming the condition that failed. `run_operation` answers a `ValueError` as a
400 carrying that sentence, which the Resolve conceptual modal shows inline and
in a toast verbatim.

`validation_reference` stays an object rather than the typed
`ValidationReference` for the same reason: a typed field would be refused by
pydantic as a 422 in its own wording, where the operator needs the 400 sentence.
`piece_model.parse_validation_reference` is what turns it into the model.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from loregarden.models.domain import Ticket
from loregarden.services.conceptual_transitions import set_conceptual
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.ticket_detail_view import ticket_detail
from loregarden.services.tickets.ticket_state_payload import ticket_state_payload
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class ConceptualChange(BaseModel):
    """A piece's conceptual flag, set or cleared, with what that direction records."""

    #: MCP callers have always been able to send keys a tool does not read.
    model_config = ConfigDict(extra="ignore", use_attribute_docstrings=True)

    ticket_id: str
    """The piece (UUID or external_id)."""
    is_conceptual: bool
    """False resolves the piece; True sends it back to conceptual."""
    validation_reference: dict[str, Any] | None = None
    """Clearing only: what shows the approach was tried or built — a done ticket
    (`{"kind": "ticket", "ticket_id": <id>}`) or an artifact on this piece
    (`{"kind": "artifact", "artifact_id": <id>}`)."""
    baseline_estimate_cycles: int | None = None
    """Clearing only: the point inside this piece's estimate range to keep as its
    baseline, which actual cycles are later compared against."""
    reason: str = ""
    """Re-setting only: which unexpected unknown surfaced."""


def _set_conceptual(session: Session, args: ConceptualChange, caller: Caller) -> Ticket:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    return set_conceptual(
        session,
        ticket,
        is_conceptual=args.is_conceptual,
        validation_reference=args.validation_reference,
        baseline_estimate_cycles=args.baseline_estimate_cycles,
        reason=args.reason,
        actor="operator" if caller.transport is Transport.REST else "agent",
    )


def _state_reply(session: Session, ticket: Ticket) -> dict[str, Any]:
    return ticket_state_payload(session, ticket.id)


#: The page refetches on success and needs the hold already gone in the same
#: payload, so REST answers the resolved ticket's detail rather than a bare ok.
_REPLIES: Mapping[Transport, Callable[[Session, Any], Any]] = {
    Transport.MCP: _state_reply,
    Transport.CLI: _state_reply,
    Transport.REST: ticket_detail,
}

CONCEPTUAL_OPERATIONS = (
    Operation(
        id=OperationId.PIECE_CONCEPTUAL_SET,
        effect=Effect.WRITE,
        args=ConceptualChange,
        handler=_set_conceptual,
        replies=_REPLIES,
    ),
)
