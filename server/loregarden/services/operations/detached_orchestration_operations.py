"""What the detached-start path is holding right now, as an operation.

The read itself is `services/detached_orchestration.detached_snapshot`: a
process-state instrument (registered runs, workers, engines), not a table, so
the handler takes no session and writes nothing.
"""

from __future__ import annotations

from loregarden.services.detached_orchestration import detached_snapshot
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel
from sqlmodel import Session


class DetachedOrchestrationsQuery(BaseModel):
    pass


def _detached_orchestrations(
    _session: Session, _args: DetachedOrchestrationsQuery, _caller: Caller
) -> dict:
    return detached_snapshot()


DETACHED_ORCHESTRATION_OPERATIONS = (
    Operation(
        id=OperationId.DETACHED_ORCHESTRATIONS,
        effect=Effect.READ,
        args=DetachedOrchestrationsQuery,
        handler=_detached_orchestrations,
        unavailable_on={
            Transport.MCP: "an instrument for its own test, not an agent-facing read",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)
