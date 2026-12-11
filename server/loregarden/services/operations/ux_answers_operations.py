"""`loregarden_record_ux_answers` as an operation: a ticket's design output.

The args model IS `UxAnswers`, subclassed to add the ticket, so the rules the
"PR UX section" check applies refuse a bad answer when it is recorded rather
than in CI on the tree's PR (`services.ux_answers`, `services.tree_ux_section`).

What the design stage may not write — `built_surface` and `revision`, the
visual lane's amendment — is held back by this tool's `ToolShape`
(`mcp/operation_tools.py`), not by leaving the fields off the model: the
amendment re-validates the composed record, so the model needs them.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import ArtifactKind
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    TicketNamedRefusal,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tree_publish_scheduler import refresh_published_tree
from loregarden.services.ux_answers import UxAnswers, next_ux_revision
from sqlmodel import Session

#: The record's own field names, taken from the model: what the stored row
#: carries, and nothing the `Call` adds. `latest_ux_answers` parses the row back
#: through a model that FORBIDS extras and raises naming the row rather than
#: returning None, so one leaked `Call` field would turn every record written
#: after it into a permanent unclearable hold.
_RECORD_FIELDS = frozenset(UxAnswers.model_fields)


class Call(UxAnswers):
    """The design output, plus the ticket it is about."""

    ticket_id: str
    """Ticket UUID or external id."""


def _record(session: Session, call: Call, _caller: Caller) -> dict[str, Any]:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=call.ticket_id)
    artifact = svc.attach_artifact(
        ticket,
        kind=ArtifactKind.UX_ANSWERS,
        title="UX answers",
        # `exclude_none`: an optional section nobody decided is ABSENT, not null.
        # A stored `"built_surface": null` would read as the design stage having
        # answered the lane's half of the record, which is the one thing its door
        # must not be able to say.
        # `revision` is the server's: one past the latest record, amendments
        # included, so a design output re-recorded after the lane amended the
        # last one is read as the newer of the two (`next_ux_revision`).
        content=call.model_dump(
            mode="json", by_alias=True, exclude_none=True, include=set(_RECORD_FIELDS)
        )
        | {"revision": next_ux_revision(session, ticket)},
    )
    refresh_published_tree(session, ticket)
    return {"ok": True, "artifact_id": artifact.id, "ticket": ticket.external_id}


UX_ANSWERS_OPERATIONS = (
    Operation(
        id=OperationId.UX_ANSWERS_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        ticket_named_refusal=TicketNamedRefusal(ticket_arg="ticket_id", subject="UX answers"),
        unavailable_on={
            Transport.REST: (
                "Decided by the ui-design stage of a ticket's run; the ticket page reads the "
                "record back rather than filing one."
            ),
        },
    ),
)
