"""`loregarden_record_fix_coverage` as an operation: how a bug's fix covers the state.

The args model IS `FixCoverage`, subclassed to add the ticket, so the shape
rules the "PR fix coverage" check applies refuse a bad answer on write
(`services.fix_coverage`). The learning is written to the memory graph in the
same call, before the record: a record exists only when its learning does.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import ArtifactKind
from loregarden.services.fix_coverage import FixCoverage
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    TicketNamedRefusal,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_scheduler import refresh_published_tree
from sqlmodel import Session

#: The record's own field names, taken from the model: what the stored row
#: carries, and nothing the `Call` adds. `latest_fix_coverage` parses the row
#: back through a model that FORBIDS extras and raises naming the row rather
#: than returning None, so one leaked `Call` field would turn every record
#: written after it into a permanent unclearable hold.
_RECORD_FIELDS = frozenset(FixCoverage.model_fields)


class Call(FixCoverage):
    """The four answers, plus the ticket they are about."""

    ticket_id: str
    """Ticket UUID or external id."""


def _record(session: Session, call: Call, _caller: Caller) -> dict[str, Any]:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=call.ticket_id)
    learning: dict[str, Any] = {}
    if call.learning:
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None:
            raise ValueError(f"{ticket.external_id} has no workspace to record its learning in")
        learning = AgentMemoryService.from_settings().append_learning(
            ticket_id=ticket.external_id,
            workspace_slug=workspace.slug,
            content=call.learning,
            title=call.learning,
            tags=["fix-coverage", *(f"invariant:{name}" for name in call.invariants)],
        )
    artifact = svc.attach_artifact(
        ticket,
        kind=ArtifactKind.FIX_COVERAGE,
        title="Fix coverage",
        content=call.model_dump(include=set(_RECORD_FIELDS)),
    )
    refresh_published_tree(session, ticket)
    return {
        "ok": True,
        "artifact_id": artifact.id,
        "ticket": ticket.external_id,
        "learning": learning,
    }


FIX_COVERAGE_OPERATIONS = (
    Operation(
        id=OperationId.FIX_COVERAGE_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        ticket_named_refusal=TicketNamedRefusal(ticket_arg="ticket_id", subject="Fix coverage"),
        unavailable_on={
            Transport.REST: (
                "Decided by the spec stage of a bug ticket's run; the PR's 'Fix coverage' "
                "section reads the record back rather than filing one."
            ),
        },
    ),
)
