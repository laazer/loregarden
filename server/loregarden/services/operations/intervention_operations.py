"""How much hand-holding tickets needed, as an operation (`services/intervention_metric.py`).

Read by agents and the CLI; no page reads it yet.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import InterventionSource
from loregarden.services.intervention_metric import intervention_report
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class InterventionQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = ""
    """One workspace, or empty for all of them."""
    days: int = Field(default=30, ge=1, le=365)
    """How many days back from now."""
    top: int = Field(default=10, ge=0, le=100)
    """How many tickets to list, most interventions first."""
    source: InterventionSource | None = None
    """Narrow the count to one record type, or omit for every attributable one.
    REFUSED for a type whose records cannot tell a person's own action from one
    the harness performed on their behalf (`block`): such a count is not
    returned with a caveat, because the headline carried exactly that caveat
    and still read a third high."""


def _report(session: Session, query: InterventionQuery, _caller: Caller) -> dict[str, Any]:
    return intervention_report(
        session,
        workspace_slug=query.workspace_slug,
        days=query.days,
        top=query.top,
        source=query.source,
    ).model_dump(mode="json")


INTERVENTION_OPERATIONS = (
    Operation(
        id=OperationId.INTERVENTION_METRIC,
        effect=Effect.READ,
        args=InterventionQuery,
        handler=_report,
        unavailable_on={
            Transport.REST: "no page reads the intervention metric yet; agents and the CLI do"
        },
    ),
)
