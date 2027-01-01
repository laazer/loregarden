"""`loregarden_record_visual_qa_result` as an operation: one visual review lane's verdict.

The args model IS `VisualQaResult`, subclassed to add the ticket and the lane's
as-built block, so a field added to the record cannot be missing from the tool
and the record's own validators word every refusal. `run_operation` validates
before this handler runs, which is why the operation declares a
`TicketNamedRefusal`: the lane is told, in the same turn, which ticket was not
recorded (`services.operations.spec.TicketNamedRefusal`).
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
from loregarden.services.ux_answers import BuiltSurface, amend_with_built_surface
from loregarden.services.visual_qa_result import VisualQaResult, stamp_capture_declaration
from pydantic import ValidationError, model_validator
from pydantic_core import PydanticCustomError
from sqlmodel import Session

#: The record's own field names, taken from the model: what the stored row
#: carries, and nothing the `Call` adds. `latest_visual_qa_result` parses the
#: row back through a model that FORBIDS extras and raises naming the row rather
#: than returning None, so one leaked `Call` field would turn every record
#: written after it into a permanent unclearable hold.
_RECORD_FIELDS = frozenset(VisualQaResult.model_fields)


class Call(VisualQaResult):
    """The record, plus the ticket it is about and the lane's as-built block.

    `built_surface` is NOT a field of `VisualQaResult`: it amends the DESIGN
    record (`ux_answers`), and on the verdict model it would be a second place
    the as-built half could be written.
    """

    ticket_id: str
    """Ticket UUID or external id."""
    built_surface: BuiltSurface | None = None
    """On a ticket whose design output names a surface: what this lane measured
    and its one-word disposition, which amends that design record so the promise
    and the build sit at one address."""

    @model_validator(mode="before")
    @classmethod
    def _only_this_tools_arguments(cls, data: object) -> object:
        """Refuse a foreign argument with the guidance that names where it belongs.

        The inherited `extra="forbid"` says only "Extra inputs are not
        permitted", which tells the lane none of the three things it needs:
        which argument it sent, that the as-built block is `built_surface`, and
        that every design field belongs to the design stage's own tool.

        `ux_answers` is a writer-owned kind precisely so the agent a reader
        judges cannot mint the row that satisfies it. The lane legitimately
        writes that kind now, so what stands between it and editing the contract
        it reports on is that its door carries no design field — and a field
        dropped in silence is one the lane believes it recorded.
        """
        if not isinstance(data, dict):  # py-org: allow-isinstance - the raw call payload
            return data
        foreign = sorted(set(data) - set(cls.model_fields))
        if foreign:
            raise PydanticCustomError(
                "foreign_argument",
                f"{', '.join(foreign)} is not an argument of this tool. The as-built block is "
                "`built_surface`; every design field (the three answers, the targets, the mode, "
                "the signature move, the authority bound) belongs to the design stage and is "
                "written with `loregarden_record_ux_answers`.",
            )
        return data


def _record(session: Session, call: Call, _caller: Caller) -> dict[str, Any]:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=call.ticket_id)
    # Amended before the verdict is stored, so a built block the surface record
    # refuses leaves neither row: the lane is told in the same turn, and nothing
    # reads a verdict whose amendment never landed.
    if call.built_surface is not None:
        try:
            amend_with_built_surface(session, ticket, call.built_surface)
        except ValidationError as exc:
            # The composed record refused it — the operate buildability rule
            # reads the design output's mode and this block together, so it can
            # only fail here, after the args model has already passed. Shaped
            # like every other refusal of this tool, or the lane is handed a
            # bare pydantic dump with no ticket in it.
            reasons = "; ".join(str(error["msg"]) for error in exc.errors())
            raise ValueError(
                f"Visual QA result for {ticket.external_id} not recorded: {reasons}"
            ) from exc
    stamped = stamp_capture_declaration(session, ticket, call)
    artifact = svc.attach_artifact(
        ticket,
        kind=ArtifactKind.VISUAL_QA_RESULT,
        title="Visual QA result",
        content=stamped.model_dump(mode="json", include=set(_RECORD_FIELDS)),
    )
    return {"ok": True, "artifact_id": artifact.id, "ticket": ticket.external_id}


VISUAL_QA_OPERATIONS = (
    Operation(
        id=OperationId.VISUAL_QA_RESULT_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        ticket_named_refusal=TicketNamedRefusal(ticket_arg="ticket_id", subject="Visual QA result"),
        unavailable_on={
            Transport.REST: (
                "Written by the visual_qa lane of a ticket's run; the Review page reads the "
                "record back rather than filing one."
            ),
        },
    ),
)
