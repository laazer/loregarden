"""The workspace dashboard's Preview section: is the workspace's dev server up.

A person's view of the app the agents are editing. An agent has its own way to
run the code it changes (`loregarden_launch_instance`), so this is REST only.
"""

from __future__ import annotations

from loregarden.services.dev_preview import PreviewStatus, preview_status
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.organization_gate_service import workspace_for_slug
from pydantic import BaseModel
from sqlmodel import Session


class WorkspaceRef(BaseModel):
    workspace_slug: str


def _preview_status(session: Session, ref: WorkspaceRef, _caller: Caller) -> PreviewStatus:
    return preview_status(workspace_for_slug(session, ref.workspace_slug))


_PERSON_ONLY = {
    Transport.MCP: "the operator's workspace dashboard; an agent runs the code it changes "
    "with loregarden_launch_instance",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}

WORKSPACE_PREVIEW_OPERATIONS = (
    Operation(
        id=OperationId.WORKSPACE_PREVIEW_STATUS,
        effect=Effect.READ,
        args=WorkspaceRef,
        handler=_preview_status,
        unavailable_on=_PERSON_ONLY,
    ),
)
