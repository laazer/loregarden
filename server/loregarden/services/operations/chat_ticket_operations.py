"""A chat turn's declaration of which ticket its work belongs to, as an operation.

The handler resolves the thread's RUNNING turn and writes one declaration
(`services.chat_turn_tickets`); `subject_for_chat_session` reads them back when
the rail publishes. REST is unavailable with a reason: the declaration is made
by the agent mid-turn, and an operator saying which ticket a turn worked on
after the fact is `record_delivery`, which already exists.
"""

from __future__ import annotations

from typing import Any

from loregarden.services.chat_turn_tickets import declare_turn_ticket
from loregarden.services.chat_wait import running_home_origin
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class Declaration(BaseModel):
    """The thread, and the ticket its current turn worked on."""

    model_config = ConfigDict(extra="forbid")

    chat_session_id: str = Field(
        min_length=1,
        description="This thread's chat session id, as the turn prompt gives it.",
    )
    ticket_id: str = Field(
        min_length=1,
        description="Ticket UUID or external id the turn's work belongs to.",
    )


def _declare(session: Session, args: Declaration, _caller: Caller) -> dict[str, Any]:
    # The ticket first, so an unknown id is the same refusal it would be on a
    # live turn rather than being masked by the no-turn answer below.
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    run = running_home_origin(session, args.chat_session_id.strip())
    if run is None:
        # A named refusal, not silence and not a stored row: with no running turn
        # there is no commit to carry the trailer, and a declaration nothing
        # publishes would read as a ticket settled by a landing that never was.
        return {
            "ok": False,
            "reason": (
                f"no running Home chat turn for session {args.chat_session_id}: "
                "a declaration is bound to the turn that publishes it"
            ),
            "ticket": ticket.external_id or ticket.id,
            "declared": [],
        }
    return {"ok": True, **declare_turn_ticket(session, run.id, ticket)}


CHAT_TICKET_OPERATIONS = (
    Operation(
        id=OperationId.CHAT_TURN_TICKET_DECLARE,
        effect=Effect.WRITE,
        args=Declaration,
        handler=_declare,
        unavailable_on={
            Transport.REST: (
                "declared by the agent from inside the turn whose commit carries the trailer; "
                "an operator naming the ticket after it landed is record_delivery, which "
                "already exists and verifies the commit against git"
            ),
        },
    ),
)
