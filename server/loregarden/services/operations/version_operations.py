"""Which commit the server and the operator's page run, as an operation.

The read itself is `services/running_version.py`; this resolves main's name
for the server's own workspace and refuses a page commit that is not one.
"""

from __future__ import annotations

from loregarden.config import settings
from loregarden.models.domain import Workspace
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.running_version import RunningVersion, running_version
from loregarden.services.self_improve_restart import SELF_IMPROVE_WORKSPACE
from loregarden.services.server_update import ServerUpdate, server_update
from pydantic import BaseModel, Field
from sqlmodel import Session, select


class VersionQuery(BaseModel):
    client: str = Field(default="", description="The commit the page was served at.")


def _running_version(session: Session, args: VersionQuery, _caller: Caller) -> RunningVersion:
    workspace = session.exec(
        select(Workspace).where(Workspace.slug == SELF_IMPROVE_WORKSPACE)
    ).first()
    # A server with no loregarden workspace row (a fresh sandbox) still has a
    # checkout; its remote's main is the only base it can mean.
    base = base_branch(workspace) if workspace else "main"
    return running_version(settings.repo_root, base, args.client)


class NoArgs(BaseModel):
    """The question takes none: there is one server."""


def _server_update(_session: Session, _args: NoArgs, _caller: Caller) -> ServerUpdate:
    return server_update(settings.repo_root)


VERSION_OPERATIONS = (
    Operation(
        id=OperationId.RUNNING_VERSION,
        effect=Effect.READ,
        args=VersionQuery,
        handler=_running_version,
        unavailable_on={
            Transport.MCP: "the page's question about itself; agents read loregarden_doctor, "
            "whose server_follows_main and dev_server_reload checks carry the server half",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
    Operation(
        id=OperationId.SERVER_UPDATE,
        effect=Effect.READ,
        args=NoArgs,
        handler=_server_update,
        unavailable_on={
            Transport.MCP: "the top bar's indicator; agents read loregarden_doctor, whose "
            "server_follows_main check says what the server waits for",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)
