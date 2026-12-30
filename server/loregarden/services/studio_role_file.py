"""Whether a built-in agent's live prompt says what its file says, and who made it differ.

Agents run on `studio_agents.role_body`; the file under `agent_context/` is only where
that text came from. The one comparison both the doctor and Agent Studio use, so the
two cannot disagree about which agents differ or why.

Files are read from `settings.seed_context_dir`, the checkout the running code ships
from, because that is what a refresh migration copies.
"""

from __future__ import annotations

import logging

from loregarden.agents.registry import AGENTS
from loregarden.config import settings
from loregarden.db.migrations_role_refresh import role_editors
from loregarden.models.domain import (
    RoleFileComparison,
    RoleFileState,
    StudioAgent,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)


class RoleFileUnreadable(ValueError):
    """The file an agent's prompt comes from could not be read."""


class NoRoleFile(ValueError):
    """The agent was made in Studio, so it has no file."""


def role_file_of(slug: str) -> str:
    """The agent's role file under `agent_context/`, or "" for one made in Studio."""
    return str(AGENTS.get(slug, {}).get("role_file") or "")


def read_role_file(role_file: str) -> str:
    try:
        return (settings.seed_context_dir / role_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RoleFileUnreadable(f"Could not read agent_context/{role_file}: {exc}") from exc


def edit_owners(built_in: bool, editors: set[str] | list[str]) -> tuple[str, ...]:
    """Whose edits a refresh would leave alone; empty when it may overwrite the text."""
    named = tuple(sorted(editors))
    return named or (() if built_in else ("the operator",))


def role_file_owners(
    session: Session, agent: StudioAgent, role_file: str
) -> tuple[str, ...] | None:
    """Who owns the difference between the live prompt and its file; None when they match."""
    if read_role_file(role_file).strip() == agent.role_body.strip():
        return None
    return edit_owners(agent.built_in, role_editors(session.connection(), agent.id))


def role_file_state(session: Session, agent: StudioAgent) -> RoleFileState:
    role_file = role_file_of(agent.slug)
    if not role_file:
        return RoleFileState.NO_FILE
    try:
        owners = role_file_owners(session, agent, role_file)
    except RoleFileUnreadable as exc:
        logger.warning("agent %r: %s", agent.slug, exc)
        return RoleFileState.UNREADABLE
    if owners is None:
        return RoleFileState.MATCHES
    return RoleFileState.EDITED if owners else RoleFileState.OUT_OF_DATE


def compare_role_file(session: Session, agent: StudioAgent) -> RoleFileComparison:
    role_file = role_file_of(agent.slug)
    if not role_file:
        raise NoRoleFile(f"{agent.slug} was made in Studio, so it has no file to compare with.")
    return RoleFileComparison(
        role_file=role_file,
        file_text=read_role_file(role_file),
        live_text=agent.role_body,
        state=role_file_state(session, agent),
    )
