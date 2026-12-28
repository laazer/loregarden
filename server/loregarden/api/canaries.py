"""Nightly canary history: every workspace's recent nights, or one workspace's.

Its own prefix rather than `/workspaces/canaries`, which `/workspaces/{slug}`
routes would shadow. Each route runs an operation (`canary_operations`).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from loregarden.api.operation_inputs import OperationQuery
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.canary_history import WorkspaceCanaries
from loregarden.services.operations import OperationId
from sqlmodel import Session

router = APIRouter(prefix="/canaries", tags=["canaries"])


class CanariesQuery(OperationQuery, operation=OperationId.CANARIES):
    """How many nights of each workspace's to return."""


class WorkspaceCanariesQuery(
    OperationQuery, operation=OperationId.WORKSPACE_CANARIES, supplied={"workspace_slug"}
):
    """How many of the workspace's nights to return."""


@router.get("", response_model=list[WorkspaceCanaries])
def list_canaries(
    query: Annotated[CanariesQuery, Query()], session: Session = Depends(get_session)
) -> list[dict]:
    """Every workspace's latest canaries, archived ones included."""
    return run_rest_operation(session, OperationId.CANARIES, query.model_dump())


@router.get("/{workspace_slug}", response_model=WorkspaceCanaries)
def get_workspace_canaries(
    workspace_slug: str,
    query: Annotated[WorkspaceCanariesQuery, Query()],
    session: Session = Depends(get_session),
) -> dict:
    """One workspace's latest canaries; a 404 for a workspace that is not there."""
    return run_rest_operation(
        session,
        OperationId.WORKSPACE_CANARIES,
        {**query.model_dump(), "workspace_slug": workspace_slug},
    )
