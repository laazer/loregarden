"""A workspace's per-command push footprints, as operations (`services/push_footprint.py`).

Read and set by agents and the CLI. The workspace's wrapped pre-push commands
read them at push time through `loregarden capacity run --push-command`, so a
change here takes effect on the next push, with no reinstall. No page sets them
yet.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import DEFAULT_PUSH_COMMAND, DockerFootprint, WorkspacePushFootprint
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.push_footprint import (
    FALLBACK_FOOTPRINT,
    FootprintSpec,
    clear_push_footprint,
    list_push_footprints,
    set_push_footprint,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

_NO_PAGE = "no page sets push footprints yet; agents and the CLI do"


class FootprintQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""


class FootprintChange(BaseModel):
    model_config = ConfigDict(
        extra="forbid", use_attribute_docstrings=True, str_strip_whitespace=True
    )

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    command: str = Field(min_length=1)
    """The lefthook pre-push command name, or '*' for the workspace default."""
    footprint: DockerFootprint | None = None
    """A named size (light, service, stack, heavy) or custom. Omit only with clear."""
    cpus: float = Field(default=0.0, ge=0)
    """For custom: cpus to reserve."""
    memory_mb: int = Field(default=0, ge=0)
    """For custom: memory to reserve."""
    instrument: str = ""
    """An expensive instrument the command applies, e.g. '--cov' or '-race'."""
    instrument_for: str = ""
    """Why: which tests the instrument is for, and what it catches there."""
    instrument_select: str = ""
    """The tests it runs over: space-separated test paths relative to the runner's
    test root (e.g. 'tests/api tests/core'), where a leading '!' excludes a path
    from those before it ('tests !tests/slow/test_x.py'). The command runs the
    selection under the instrument and the rest without it."""
    clear: bool = False
    """Remove this command's row instead; it then reserves the workspace default."""


def _row(row: WorkspacePushFootprint) -> dict[str, Any]:
    return {
        "command": row.command,
        "footprint": row.footprint.value,
        "cpus": row.cpus,
        "memory_mb": row.memory_mb,
        "instrument": row.instrument,
        "instrument_for": row.instrument_for,
        "instrument_select": row.instrument_select,
        "updated_at": row.updated_at.isoformat(),
    }


def _list(session: Session, query: FootprintQuery, _caller: Caller) -> dict[str, Any]:
    return {
        "workspace_slug": query.workspace_slug,
        "default_command": DEFAULT_PUSH_COMMAND,
        "fallback": FALLBACK_FOOTPRINT.value,
        "footprints": [_row(row) for row in list_push_footprints(session, query.workspace_slug)],
    }


def _set(session: Session, change: FootprintChange, _caller: Caller) -> dict[str, Any]:
    if change.clear:
        existed = clear_push_footprint(session, change.workspace_slug, change.command)
        return {"cleared": existed, "command": change.command}
    if change.footprint is None:
        raise ValueError("give a footprint, or clear: true")
    row = set_push_footprint(
        session,
        change.workspace_slug,
        FootprintSpec(
            command=change.command,
            footprint=change.footprint,
            cpus=change.cpus,
            memory_mb=change.memory_mb,
            instrument=change.instrument,
            instrument_for=change.instrument_for,
            instrument_select=change.instrument_select,
        ),
    )
    return {"footprint": _row(row)}


PUSH_FOOTPRINT_OPERATIONS = (
    Operation(
        id=OperationId.PUSH_FOOTPRINTS,
        effect=Effect.READ,
        args=FootprintQuery,
        handler=_list,
        unavailable_on={Transport.REST: _NO_PAGE},
    ),
    Operation(
        id=OperationId.PUSH_FOOTPRINT_SET,
        effect=Effect.WRITE,
        args=FootprintChange,
        handler=_set,
        unavailable_on={Transport.REST: _NO_PAGE},
    ),
)
