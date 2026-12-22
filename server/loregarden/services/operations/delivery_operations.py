"""`loregarden_record_delivery` as an operation: a delivery that named another ticket.

The recorder is `services.delivery_record`; this is its MCP and CLI spelling.
No page offers it: a ticket closed as "already shipped under another ticket" is
closed at triage or from a chat turn, which is where the commit was read.
"""

from __future__ import annotations

from loregarden.services.delivery_record import RecordedDelivery, record_delivery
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


class RecordDeliveryArgs(BaseModel):
    model_config = ConfigDict(extra="ignore", use_attribute_docstrings=True)

    ticket_id: str
    """The done ticket whose work the commit delivered: UUID or external id."""

    commit: str
    """The commit on the workspace's base that carries the work, as a sha or any ref."""

    reason: str
    """How that was read: the other ticket or PR it shipped under, and what proves it."""


def _record(session: Session, args: RecordDeliveryArgs, _caller: Caller) -> RecordedDelivery:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    return record_delivery(session, ticket, args.commit, args.reason)


DELIVERY_OPERATIONS = (
    Operation(
        id=OperationId.DELIVERY_RECORD,
        effect=Effect.WRITE,
        args=RecordDeliveryArgs,
        handler=_record,
        unavailable_on={
            Transport.REST: (
                "No page offers it. A ticket closed as already shipped under another ticket "
                "is closed at triage or from a chat turn, which is where the commit was read."
            ),
        },
    ),
)
