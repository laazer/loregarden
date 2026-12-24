"""A workspace's test-time metrics (`services/workspace_metrics.py`), as an operation.

Read by the workspace Metrics page, on REST only: an agent asking how long a
suite takes reads the push log or the merge queue directly, and the page is a
person's view of the trend.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain.enums import utcnow
from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId, Transport
from loregarden.services.organization_gate_service import workspace_for_slug
from loregarden.services.workspace_metrics import WINDOWS, workspace_metrics
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import Session

_NOT_FOR_AGENTS = {
    Transport.MCP: "the Metrics page's read; an agent reads the merge queue "
    "(loregarden_merge_queue_status) or the push run log itself",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}


class WorkspaceMetricsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    days: int = 30
    """The window, in days: 14, 30 or 90."""

    @field_validator("days")
    @classmethod
    def _a_window_the_page_offers(cls, days: int) -> int:
        if days not in WINDOWS:
            raise ValueError(f"days must be one of {WINDOWS}, got {days}")
        return days


def _metrics(session: Session, query: WorkspaceMetricsQuery, _caller: Caller) -> dict[str, Any]:
    workspace = workspace_for_slug(session, query.workspace_slug)
    return workspace_metrics(session, workspace, query.days, utcnow()).model_dump(mode="json")


WORKSPACE_METRICS_OPERATIONS = (
    Operation(
        id=OperationId.WORKSPACE_METRICS,
        effect=Effect.READ,
        args=WorkspaceMetricsQuery,
        handler=_metrics,
        unavailable_on=_NOT_FOR_AGENTS,
    ),
)
