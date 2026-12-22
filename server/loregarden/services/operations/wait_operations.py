"""The Schedule page's calls on waits, as operations: the board of what waits,
and waking a parked ticket now (lg-living-map-3462).

Both are a person's tools. An agent parks a ticket with a wait through the
ticket write, and the wake sweep wakes it; it has no reason to read the board
or wake a ticket early on the operator's behalf. So each is offered on REST
only. Moving a wait's date and editing its reason go through the ticket PATCH.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import OrchestratorDecision
from loregarden.models.domain.wait_tables import WaitSettlement
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.organization_gate_service import workspace_for_slug
from loregarden.services.wait_wake import wake_wait
from loregarden.services.waiting_board import waiting_board
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

#: Who a wake from the page is recorded as.
PERSON_WAKE_ACTOR = "human"


class BoardQuery(BaseModel):
    workspace_slug: str


class WakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wait_id: str


def _board(session: Session, query: BoardQuery, _caller: Caller) -> dict[str, Any]:
    return waiting_board(session, workspace_for_slug(session, query.workspace_slug))


def _wake(session: Session, request: WakeRequest, _caller: Caller) -> dict[str, str]:
    ticket = wake_wait(
        session,
        request.wait_id,
        how=WaitSettlement.WOKEN,
        decision=OrchestratorDecision.WOKEN_BY_PERSON,
        actor=PERSON_WAKE_ACTOR,
    )
    return {"ticket_id": ticket.id, "external_id": ticket.external_id, "state": ticket.state.value}


_PERSON_ONLY = {
    Transport.MCP: "the operator's Schedule page; an agent parks a ticket through "
    "the ticket write and the wake sweep wakes it",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}

WAIT_OPERATIONS = (
    Operation(
        id=OperationId.WAITING_BOARD,
        effect=Effect.READ,
        args=BoardQuery,
        handler=_board,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.WAIT_WAKE,
        effect=Effect.WRITE,
        args=WakeRequest,
        handler=_wake,
        unavailable_on=_PERSON_ONLY,
    ),
)
