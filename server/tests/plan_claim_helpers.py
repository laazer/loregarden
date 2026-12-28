"""Attach a plan the way a planner does, so its files are claimed and ordered."""

from __future__ import annotations

from loregarden.models.domain import AgentRun, ArtifactKind, Ticket
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session


def attach_plan(
    session: Session, ticket: Ticket, files: list[str], *, run: AgentRun | None = None
) -> None:
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={
            "approach": "x",
            "modules_touched": files,
            "premises_checked": [{"claim": "x", "checked": "x.py:1", "holds": True}],
        },
        run_id=run.id if run else None,
    )
