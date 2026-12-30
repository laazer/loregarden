"""Whether a skill's live text says what its `SKILL.md` says, and how much of it arrives.

The skill half of `studio_role_file`: the one comparison both the doctor and Agent
Studio use. A skill has one more way to go wrong. A prompt carries only its first
`SKILL_PROMPT_CAP` characters, so a skill can be current and still not reach the agent.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.config import settings
from loregarden.db.versions.resync_method_skills import skill_editors
from loregarden.models.domain import (
    RoleFileState,
    Skill,
    SkillFileComparison,
    SkillPromptText,
    StudioSkillView,
)
from loregarden.services.skill_service import parse_skill_markdown
from loregarden.services.studio_role_file import (
    NoRoleFile,
    RoleFileUnreadable,
    edit_owners,
    read_role_file,
)
from loregarden.services.thresholds.interpolate import resolve_into
from loregarden.skills.registry import SKILL_PROMPT_CAP
from sqlmodel import Session

logger = logging.getLogger(__name__)


def skill_file_of(slug: str) -> str:
    """The skill's file under `agent_context/`, or "" for one installed or made in Studio."""
    skill_file = Path("skills") / slug / "SKILL.md"
    return skill_file.as_posix() if (settings.seed_context_dir / skill_file).is_file() else ""


def _file_body(slug: str, skill_file: str) -> str:
    return parse_skill_markdown(slug, read_role_file(skill_file)).body


def skill_file_owners(session: Session, skill: Skill, skill_file: str) -> tuple[str, ...] | None:
    """Who owns the difference between the live text and its file; None when they match."""
    if _file_body(skill.slug, skill_file).strip() == skill.body.strip():
        return None
    return edit_owners(skill.built_in, skill_editors(session.connection(), skill.id))


def _file_state(session: Session, skill: Skill, skill_file: str) -> RoleFileState:
    if not skill_file:
        return RoleFileState.NO_FILE
    try:
        owners = skill_file_owners(session, skill, skill_file)
    except RoleFileUnreadable as exc:
        logger.warning("skill %r: %s", skill.slug, exc)
        return RoleFileState.UNREADABLE
    if owners is None:
        return RoleFileState.MATCHES
    return RoleFileState.EDITED if owners else RoleFileState.OUT_OF_DATE


def with_file_and_reach(session: Session, skill: Skill, view: StudioSkillView) -> StudioSkillView:
    """`view`, saying also how the skill stands against its file and the prompt cap."""
    skill_file = skill_file_of(skill.slug)
    view.role_file = skill_file
    view.role_file_state = _file_state(session, skill, skill_file)
    view.prompt_length = len(resolve_into(skill.body, None))
    view.prompt_cap = SKILL_PROMPT_CAP
    return view


def skill_prompt_text(skill: Skill) -> SkillPromptText:
    """The skill as a prompt carries it, split where the cap cuts it."""
    text = resolve_into(skill.body, None)
    return SkillPromptText(kept=text[:SKILL_PROMPT_CAP], cut=text[SKILL_PROMPT_CAP:])


def compare_skill_file(session: Session, skill: Skill) -> SkillFileComparison:
    skill_file = skill_file_of(skill.slug)
    if not skill_file:
        raise NoRoleFile(f"{skill.slug} has no file to compare with.")
    file_text = _file_body(skill.slug, skill_file)
    return SkillFileComparison(
        role_file=skill_file,
        file_text=file_text,
        live_text=skill.body,
        state=_file_state(session, skill, skill_file),
        file_cut=max(0, len(resolve_into(file_text, None)) - SKILL_PROMPT_CAP),
    )
