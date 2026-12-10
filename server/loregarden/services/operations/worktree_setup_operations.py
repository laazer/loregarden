"""A workspace's worktree setup steps, as operations (`services/worktree_environment.py`).

The read auto-approves. The write stores commands the server runs, without a
sandbox, in every fresh tree of the workspace, so it reaches the inbox like any
write and an orchestrated run may not call it at all
(`ORCHESTRATED_DENIED_MCP_TOOLS`).
"""

from __future__ import annotations

from typing import Any

from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId, Transport
from loregarden.services.organization_gate_service import workspace_for_slug
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_environment import (
    WorktreeSetupStep,
    detected_steps,
    dump_setup_steps,
    parse_setup_steps,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class SetupQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""


class SetupChange(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    steps: list[WorktreeSetupStep]
    """The whole ordered list, replacing the stored one: each {dir, command, env},
    run without a shell in every fresh tree. [] goes back to detecting from the
    tree's lockfiles."""


def _state(session: Session, workspace_slug: str) -> dict[str, Any]:
    ws = workspace_for_slug(session, workspace_slug)
    root = resolve_workspace_root(ws)
    stored = parse_setup_steps(ws.worktree_setup_json)
    detected = detected_steps(root, root)
    return {
        "workspace_slug": ws.slug,
        "stored": [step.model_dump(mode="json") for step in stored],
        "detected": [step.model_dump(mode="json") for step in detected],
        "runs": "stored" if stored else "detected",
    }


def _read(session: Session, query: SetupQuery, _caller: Caller) -> dict[str, Any]:
    return _state(session, query.workspace_slug)


def _set(session: Session, change: SetupChange, _caller: Caller) -> dict[str, Any]:
    ws = workspace_for_slug(session, change.workspace_slug)
    root = resolve_workspace_root(ws)
    for step in change.steps:
        step.runs_in(root)
    ws.worktree_setup_json = dump_setup_steps(change.steps)
    session.add(ws)
    session.commit()
    return _state(session, change.workspace_slug)


#: No page edits or shows these yet; the operator sets them from the CLI
#: (`loregarden-cli.sh mcp call loregarden_set_worktree_setup …`) or a chat turn.
_NO_PAGE = "no settings page shows a workspace's worktree setup yet"

WORKTREE_SETUP_OPERATIONS = (
    Operation(
        id=OperationId.WORKTREE_SETUP,
        effect=Effect.READ,
        args=SetupQuery,
        handler=_read,
        unavailable_on={Transport.REST: _NO_PAGE},
    ),
    Operation(
        id=OperationId.WORKTREE_SETUP_SET,
        effect=Effect.WRITE,
        args=SetupChange,
        handler=_set,
        unavailable_on={Transport.REST: _NO_PAGE},
    ),
)
