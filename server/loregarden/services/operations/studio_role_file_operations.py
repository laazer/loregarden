"""An agent's live prompt against its file, as operations: read the two side by side,
and put the file's text back.

Agent Studio only. What an agent runs on is the operator's to change, and an agent
that wants to know whether a prompt has gone stale reads `loregarden_doctor`'s live
prompt check, which uses the same comparison (`services/studio_role_file.py`).
"""

from __future__ import annotations

from typing import Any

from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId, Transport
from loregarden.services.studio_service import StudioService
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

_NOT_FOR_AGENTS = {
    Transport.MCP: "Agent Studio's own; agents read loregarden_doctor's live prompt check",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}


class RoleFileRef(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    slug: str = Field(min_length=1)
    """The agent."""


def _compare(session: Session, args: RoleFileRef, _caller: Caller) -> dict[str, Any]:
    return StudioService(session).compare_agent_role_file(args.slug).model_dump(mode="json")


def _use(session: Session, args: RoleFileRef, _caller: Caller) -> dict[str, Any]:
    return StudioService(session).use_agent_role_file(args.slug).model_dump(mode="json")


STUDIO_ROLE_FILE_OPERATIONS = (
    Operation(
        id=OperationId.STUDIO_ROLE_FILE_COMPARE,
        effect=Effect.READ,
        args=RoleFileRef,
        handler=_compare,
        unavailable_on=_NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.STUDIO_ROLE_FILE_USE,
        effect=Effect.WRITE,
        args=RoleFileRef,
        handler=_use,
        unavailable_on=_NOT_FOR_AGENTS,
    ),
)
