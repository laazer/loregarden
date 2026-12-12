"""Re-choosing an initiative's structure archetype, as one operation.

lg-construction-view-2895, UX-2. The choice is recorded so it does not flip as
pieces are added, so changing it is an explicit action with a record — which is
why it is not part of `TICKET_UPDATE`'s patch, for the reason
`operations/conceptual.py` already records about `is_conceptual`: a patch field
is reachable from every bulk ticket edit and every agent's
`loregarden_update_ticket` call, which is the opposite of "does not change when
pieces are added".

`archetype` stays `str` rather than the `StructureArchetype` enum on purpose. A
typed field would be refused by pydantic as a 422 in ITS wording, where the
operator needs UX-3's sentence (c) as a 400 — the same reasoning
`operations/conceptual.py` records for `validation_reference`.

The reply names BOTH ENDS of the move on every transport, so an operator can
read back what they changed without a second call. REST additionally carries
the ticket detail, because the surface that shows the structure refetches.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from loregarden.services.archetype_choice import ArchetypeChange, set_archetype
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.ticket_detail_view import ticket_detail
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class ArchetypeChoiceArgs(BaseModel):
    """Which initiative, and which of the three archetypes to draw it as."""

    #: MCP callers have always been able to send keys a tool does not read.
    model_config = ConfigDict(extra="ignore", use_attribute_docstrings=True)

    ticket_id: str
    """The initiative (UUID or external_id)."""
    archetype: str
    """`tower`, `bridge` or `village`. Typed as a string so an unknown name is
    refused with the sentence naming the three, not pydantic's own wording."""
    reason: str = ""
    """Optional: why the structure is being re-shaped, recorded on the event."""


def _set_archetype(session: Session, args: ArchetypeChoiceArgs, caller: Caller) -> ArchetypeChange:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=args.ticket_id)
    return set_archetype(
        session,
        ticket,
        archetype=args.archetype,
        actor="operator" if caller.transport is Transport.REST else "agent",
        reason=args.reason,
    )


def _move_reply(_session: Session, change: ArchetypeChange) -> dict[str, Any]:
    return {
        "summary": change.summary,
        "previous": change.previous.value if change.previous is not None else None,
        "chosen": change.chosen.value,
    }


def _detail_reply(session: Session, change: ArchetypeChange) -> dict[str, Any]:
    return {**_move_reply(session, change), "ticket": ticket_detail(session, change.ticket)}


_REPLIES: Mapping[Transport, Callable[[Session, Any], Any]] = {
    Transport.MCP: _move_reply,
    Transport.CLI: _move_reply,
    Transport.REST: _detail_reply,
}

ARCHETYPE_OPERATIONS = (
    Operation(
        id=OperationId.INITIATIVE_ARCHETYPE_SET,
        effect=Effect.WRITE,
        args=ArchetypeChoiceArgs,
        handler=_set_archetype,
        replies=_REPLIES,
    ),
)
