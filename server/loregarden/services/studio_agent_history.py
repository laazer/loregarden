"""An agent's saved versions, each with what it changed from the one before.

Snapshots hold whole rows, so what a version changed is worked out here on read. Most
versions are startup offering new MCP tools; telling those from a change to the prompt
is what lets Studio put the few that matter first.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass

from loregarden.agents.tool_grants import parse_tool_grants
from loregarden.db.migrations_block_kind_prompts import AUTOMATED_EDITORS
from loregarden.models.domain import (
    StudioAgent,
    StudioAgentVersion,
    StudioAgentVersionView,
    VersionChange,
)
from loregarden.services.studio_agent_views import agent_snapshot_view
from sqlmodel import Session, col, select

_TOOLS = "mcp_tools_json"
_GRANTS = "tool_grants_json"
#: Fields a version can change that are neither the prompt nor who the agent is.
_SETTINGS = (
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
)


@dataclass(frozen=True)
class _Step:
    """One version beside what came before it."""

    row: StudioAgentVersion
    snapshot: dict
    change: VersionChange
    changed_settings: list[str]
    added_tools: list[str]
    #: None when this version was saved without its prompt.
    prompt: str | None
    #: The nearest earlier prompt that was saved.
    prompt_before: str | None

    def view(self) -> StudioAgentVersionView:
        return StudioAgentVersionView(
            version=self.row.version,
            created_by=self.row.created_by,
            change_note=self.row.change_note,
            created_at=self.row.created_at,
            by_person=self.row.created_by not in AUTOMATED_EDITORS,
            change=self.change,
            changed_settings=self.changed_settings,
            added_tools=self.added_tools,
        )


def _tools(snapshot: dict) -> list[str]:
    return [str(name) for name in json.loads(snapshot.get(_TOOLS) or "[]")]


def _same(field: str, before: object, after: object) -> bool:
    """Whether a column means the same in both. A first save from Studio writes every tool
    grant out in full where the row held `{}`, which grants exactly the same."""
    if before == after:
        return True
    return field == _GRANTS and parse_tool_grants(str(before)) == parse_tool_grants(str(after))


def _change(row: StudioAgentVersion, prompt_changed: bool, settings: list[str]) -> VersionChange:
    if prompt_changed:
        return VersionChange.PROMPT
    if row.created_by in AUTOMATED_EDITORS and settings == [_TOOLS]:
        return VersionChange.TOOLS
    return VersionChange.SETTINGS


def _steps(session: Session, agent: StudioAgent) -> Iterator[_Step]:
    """Every version, oldest first."""
    rows = session.exec(
        select(StudioAgentVersion)
        .where(StudioAgentVersion.agent_id == agent.id)
        .order_by(col(StudioAgentVersion.version))
    ).all()
    before: dict | None = None
    prompt_before: str | None = None
    for row in rows:
        snapshot = json.loads(row.snapshot_json or "{}")
        prompt = snapshot.get("role_body")
        if before is None:
            change, changed, added = VersionChange.FIRST, [], []
        else:
            # A column added since the last version is absent from it, not changed.
            changed = [
                field
                for field in _SETTINGS
                if field in snapshot
                and field in before
                and not _same(field, before[field], snapshot[field])
            ]
            had = set(_tools(before))
            added = [name for name in _tools(snapshot) if name not in had]
            # Only a role refresh ever saved a version without its prompt.
            prompt_changed = prompt is None or prompt.strip() != (prompt_before or "").strip()
            change = _change(row, prompt_changed, changed)
        yield _Step(row, snapshot, change, changed, added, prompt, prompt_before)
        before = snapshot
        prompt_before = prompt if prompt is not None else prompt_before


def agent_versions(session: Session, agent: StudioAgent) -> list[StudioAgentVersionView]:
    """Every version, newest first."""
    return [step.view() for step in _steps(session, agent)][::-1]


def agent_version(
    session: Session, agent: StudioAgent, version: int, *, registered_servers: frozenset[str]
) -> StudioAgentVersionView:
    step = next((s for s in _steps(session, agent) if s.row.version == version), None)
    if step is None:
        raise ValueError(f"Version {version} not found for agent {agent.slug}")
    view = step.view()
    view.prompt = step.prompt
    view.prompt_before = step.prompt_before
    view.snapshot = agent_snapshot_view(agent, step.snapshot, registered_servers=registered_servers)
    return view
