"""Nightly canary history and the switch that runs them, as operations.

The Workspaces table reads every workspace's last week; a workspace's dashboard
reads its last month (`services/canary_history.py`). Both are reads, offered on
REST only: an agent asking how a workspace's canary went reads
`loregarden_doctor`'s `nightly_canary` check, which names the stage and the cause.

Settings reads and sets the switch for every workspace (`services/canary_settings.py`),
also on REST only: whether the machine spends a night's capacity on canaries is
the operator's call, not an agent's.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import Workspace
from loregarden.services.canary_history import MAX_NIGHTS, TABLE_NIGHTS, workspace_canaries
from loregarden.services.canary_settings import canary_setting, store_canaries_enabled
from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId, Transport
from loregarden.services.organization_gate_service import workspace_for_slug
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

#: Nights a workspace's dashboard reads.
DASHBOARD_NIGHTS = 30

_NOT_FOR_AGENTS = {
    Transport.MCP: "the pages' read; agents read loregarden_doctor's nightly_canary check, "
    "which names the stage and cause of the last canary",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}

_OPERATOR_ONLY = {
    Transport.MCP: "whether the machine spends its nights on canaries is the operator's call, "
    "made in Settings; an agent reads the outcome in loregarden_doctor's nightly_canary check",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}


class CanarySettingQuery(BaseModel):
    """Takes nothing."""

    model_config = ConfigDict(extra="forbid")


class CanarySettingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    enabled: bool
    """Whether nightly canaries run for every workspace (a profile may still turn one off)."""


class CanariesQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    nights: int = Field(default=TABLE_NIGHTS, ge=1, le=MAX_NIGHTS)
    """How many of each workspace's latest nights to return."""


class WorkspaceCanariesQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    nights: int = Field(default=DASHBOARD_NIGHTS, ge=1, le=MAX_NIGHTS)
    """How many of its latest nights to return."""


def _all(session: Session, query: CanariesQuery, _caller: Caller) -> list[dict[str, Any]]:
    workspaces = list(session.exec(select(Workspace).order_by(Workspace.slug)).all())
    return [
        history.model_dump(mode="json")
        for history in workspace_canaries(session, workspaces, query.nights)
    ]


def _one(session: Session, query: WorkspaceCanariesQuery, _caller: Caller) -> dict[str, Any]:
    workspace = workspace_for_slug(session, query.workspace_slug)
    [history] = workspace_canaries(session, [workspace], query.nights)
    return history.model_dump(mode="json")


def _setting(session: Session, _args: CanarySettingQuery, _caller: Caller) -> dict[str, Any]:
    return canary_setting(session).model_dump(mode="json")


def _set_setting(session: Session, args: CanarySettingUpdate, _caller: Caller) -> dict[str, Any]:
    return store_canaries_enabled(session, args.enabled).model_dump(mode="json")


CANARY_OPERATIONS = (
    Operation(
        id=OperationId.CANARIES,
        effect=Effect.READ,
        args=CanariesQuery,
        handler=_all,
        unavailable_on=_NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.WORKSPACE_CANARIES,
        effect=Effect.READ,
        args=WorkspaceCanariesQuery,
        handler=_one,
        unavailable_on=_NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.CANARY_SETTING,
        effect=Effect.READ,
        args=CanarySettingQuery,
        handler=_setting,
        unavailable_on=_OPERATOR_ONLY,
    ),
    Operation(
        id=OperationId.CANARY_SETTING_SET,
        effect=Effect.WRITE,
        args=CanarySettingUpdate,
        handler=_set_setting,
        unavailable_on=_OPERATOR_ONLY,
    ),
)
