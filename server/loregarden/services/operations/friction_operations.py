"""Friction as operations: filing one record, and reading one loop's evidence.

The args model IS `FrictionRecord`, subclassed to add the ticket and the run, so
every refusal the shape rules make (`services.friction.schemas`) is made on
write, on every transport, rather than restated here.

REST is unavailable with a reason, not by omission: filing is something an agent
does from inside a run it is having trouble in, and the surface that READS the
roll-up is read-only by design (AC10), so an operator write path would be a
second way in that no criterion asks for.

A valid call writes one `friction_loops` row on the first filing of a key, or
none on a later one, plus exactly one `friction_evidence` row — and leaves the
`tickets` row count unchanged. "Without creating a ticket" is the criterion.

The per-loop evidence READ is the mirror image: offered on REST alone, because
AC12 says the panel fetches it when a row is expanded and there is NO MCP read
tool for it — the roll-up already rides the plan view both transports return, so
a second read tool would be a second answer to "what does this initiative look
like". `INITIATIVE_CYCLES` next door is the same shape for the same reason.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.initiative_schemas import FrictionEvidenceList
from loregarden.services.friction import FrictionRecord, evidence_for_loop, record_friction
from loregarden.services.initiative_service import load_initiative
from loregarden.services.operations.initiatives import PlanNotFound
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


class Call(FrictionRecord):
    """The record, plus the ticket and run it was filed from."""

    ticket_id: str
    """Ticket UUID or external id — the ticket the filing run is on. Named,
    never created."""
    run_id: str = ""
    """The run that filed it. Stored as given: a filing from a chat turn, or
    from a stage whose run row is not written yet, is not refused."""


def _record(session: Session, call: Call, caller: Caller) -> dict[str, Any]:
    ticket = OrchestrationCallbackService(session).resolve_ticket(ticket_id=call.ticket_id)
    # `Call` IS a `FrictionRecord`, so the validated call is the record: there
    # is nothing to copy across, and no field can be added to the record and
    # missed by the tool (`asserted_claims.py` is the counter-example).
    return record_friction(session, call, ticket=ticket, run_id=call.run_id or caller.run_id)


class EvidenceRef(BaseModel):
    """Which loop, under which initiative. Both halves are required: the read is
    scoped to the initiative exactly as `evidence_count` is."""

    model_config = ConfigDict(extra="forbid")

    initiative_id: str
    """Initiative id, or its external id (e.g. init-tinkercg-build-1)."""
    loop_key: str
    """The loop's key, as the plan payload's loop row carries it."""


def _evidence(session: Session, args: EvidenceRef, _caller: Caller) -> FrictionEvidenceList:
    """One loop's filings under this initiative, or a 404.

    Four things are one answer here, and all four are "not there": an unknown
    initiative, a milestone in the initiative slot (a plan graph is rooted at
    one, as `GET /plan` beside it already holds), an unknown loop key, and a
    loop whose every filing is outside this initiative's plan graph. The last is
    the one worth stating: an empty 200 would read as "this loop has no
    evidence" for a loop that is merely not under this initiative — a different
    answer to a different question, rendered identically.
    """
    try:
        initiative = load_initiative(session, args.initiative_id)
    except LookupError as exc:
        raise PlanNotFound(str(exc)) from exc
    found = evidence_for_loop(session, initiative, args.loop_key, now=utcnow())
    if found is None:
        raise PlanNotFound(
            f"No friction evidence under {initiative.external_id or initiative.id} "
            f"for loop {args.loop_key}"
        )
    return found


FRICTION_OPERATIONS = (
    Operation(
        id=OperationId.FRICTION_RECORD,
        effect=Effect.WRITE,
        args=Call,
        handler=_record,
        # No `ticket_named_refusal`: that re-wording is opt-in for the three
        # record tools whose payload is stored as artifact content, and
        # `test_record_tools_as_operations.py` holds every other ticket-scoped
        # operation to the PLAIN `ValidationError`, unchanged and with no query
        # on the failure path. Nothing here asks for the ticket in a shape
        # refusal, and R8's refusal names the id anyway (`TicketNotFound`).
        unavailable_on={
            Transport.REST: (
                "Filed by an agent from inside the run that met the friction; the plan page's "
                "Friction tab is read-only by design (AC10), so there is no operator write path "
                "and no draft for an error notice to preserve."
            ),
        },
    ),
    Operation(
        id=OperationId.FRICTION_EVIDENCE_READ,
        effect=Effect.READ,
        args=EvidenceRef,
        handler=_evidence,
        unavailable_on={
            Transport.MCP: (
                "AC12: an agent reads the loops and their evidence counts on "
                "get_initiative_plan, and a second read tool would be a second answer to "
                "what this initiative looks like; the per-loop rows are the panel's read"
            ),
            Transport.CLI: (
                "the CLI runs MCP's tools, which carry the loops and their counts on the plan read"
            ),
        },
    ),
)
