"""An agent's saved versions, each with what it changed from the one before.

Most versions are startup offering new MCP tools; telling those from a change to the
prompt is what lets Studio put the few that matter first.
"""

from __future__ import annotations

import json

from loregarden.agents.tool_grants import parse_tool_grants
from loregarden.db.migrations_block_kind_prompts import AUTOMATED_EDITORS
from loregarden.models.domain import (
    StudioAgent,
    StudioAgentVersion,
    StudioAgentVersionView,
    VersionChange,
)
from loregarden.services.prompt_history import SnapshotFields, VersionStep, version_steps
from loregarden.services.studio_agent_views import agent_snapshot_view
from sqlmodel import Session, col, select

_TOOLS = "mcp_tools_json"
_GRANTS = "tool_grants_json"


def _same(field: str, before: object, after: object) -> bool:
    """A first save from Studio writes every tool grant out in full where the row held
    `{}`, which grants exactly the same."""
    if before == after:
        return True
    return field == _GRANTS and parse_tool_grants(str(before)) == parse_tool_grants(str(after))


_FIELDS = SnapshotFields(
    body="role_body",
    settings=(
        "name",
        "description",
        "default_model",
        "timeout",
        "default_skill",
        "mcp_enabled",
        _TOOLS,
        "gate_checks_json",
        "handoff_checks_json",
        _GRANTS,
    ),
    same=_same,
)


def _tools(snapshot: dict) -> list[str]:
    return [str(name) for name in json.loads(snapshot.get(_TOOLS) or "[]")]


def _view(step: VersionStep) -> StudioAgentVersionView:
    by_person = step.row.created_by not in AUTOMATED_EDITORS
    offered_tools = (
        step.change is VersionChange.SETTINGS
        and not by_person
        and step.changed_settings == [_TOOLS]
    )
    had = set(_tools(step.snapshot_before))
    first = step.change is VersionChange.FIRST
    return StudioAgentVersionView(
        version=step.row.version,
        created_by=step.row.created_by,
        change_note=step.row.change_note,
        created_at=step.row.created_at,
        by_person=by_person,
        change=VersionChange.TOOLS if offered_tools else step.change,
        changed_settings=step.changed_settings,
        added_tools=[] if first else [name for name in _tools(step.snapshot) if name not in had],
    )


def _steps(session: Session, agent: StudioAgent) -> list[VersionStep]:
    """Every version, oldest first."""
    rows = session.exec(
        select(StudioAgentVersion)
        .where(StudioAgentVersion.agent_id == agent.id)
        .order_by(col(StudioAgentVersion.version))
    ).all()
    return list(version_steps(rows, _FIELDS))


def agent_versions(session: Session, agent: StudioAgent) -> list[StudioAgentVersionView]:
    """Every version, newest first."""
    return [_view(step) for step in _steps(session, agent)][::-1]


def agent_version(
    session: Session, agent: StudioAgent, version: int, *, registered_servers: frozenset[str]
) -> StudioAgentVersionView:
    step = next((s for s in _steps(session, agent) if s.row.version == version), None)
    if step is None:
        raise ValueError(f"Version {version} not found for agent {agent.slug}")
    view = _view(step)
    view.prompt = step.prompt
    view.prompt_before = step.prompt_before
    view.snapshot = agent_snapshot_view(agent, step.snapshot, registered_servers=registered_servers)
    return view
