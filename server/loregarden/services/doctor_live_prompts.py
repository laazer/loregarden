"""The doctor's check that live prompts say what their files say.

Agents run on `studio_agents.role_body` and `skills.body`. Editing the file under
`agent_context/` changes neither on an existing install until a migration copies
it in, and forgetting the migration shows nowhere: the learning agent was sent to
a file that did not exist for months after `learning_v1.md` was corrected.

Two kinds of difference, told apart by the rule the refresh migrations use
(`role_editors`, `skill_editors`): a row nobody edited is stale and fails the
check; a row a person owns differs on purpose, so it is named and passes.

Files are read from `settings.seed_context_dir`, the checkout the running code
ships from, because that is what a migration copies. `repo_root` is ignored: these
prompts are loregarden's own, whichever workspace is being checked.

`tests/test_prompt_edits_ship_a_migration.py` is the other half: it stops a branch
from editing a prompt file without the migration.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from loregarden.config import settings
from loregarden.db.versions.resync_method_skills import skill_editors
from loregarden.models.domain import (
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    Skill,
    StudioAgent,
    Workspace,
)
from loregarden.services.skill_service import parse_skill_markdown
from loregarden.services.studio_role_file import edit_owners, role_file_of, role_file_owners
from sqlmodel import Session, col, select


@dataclass(frozen=True)
class DriftedPrompt:
    """A live prompt that differs from its file, and who owns the difference."""

    name: str
    file: str
    #: People whose edits a refresh would not overwrite; empty means stale.
    owners: tuple[str, ...]


def drifted_prompts(session: Session) -> list[DriftedPrompt]:
    """Every built-in agent and skill whose live text differs from its file."""
    return [*_drifted_roles(session), *_drifted_skills(session)]


def _drifted_roles(session: Session) -> Iterator[DriftedPrompt]:
    for agent in session.exec(select(StudioAgent).order_by(col(StudioAgent.slug))).all():
        role_file = role_file_of(agent.slug)
        if not role_file:
            continue
        owners = role_file_owners(session, agent, role_file)
        if owners is not None:
            yield DriftedPrompt(f"agent {agent.slug}", role_file, owners)


def _drifted_skills(session: Session) -> Iterator[DriftedPrompt]:
    conn = session.connection()
    for skill in session.exec(select(Skill).order_by(col(Skill.slug))).all():
        path = settings.seed_context_dir / "skills" / skill.slug / "SKILL.md"
        if not path.is_file():
            continue  # An installed or operator-written skill has no file to match.
        parsed = parse_skill_markdown(skill.slug, path.read_text(encoding="utf-8"))
        if parsed.body.strip() != skill.body.strip():
            owners = edit_owners(skill.built_in, skill_editors(conn, skill.id))
            yield DriftedPrompt(f"skill {skill.slug}", f"skills/{skill.slug}/SKILL.md", owners)


def check_live_prompts_current(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Built-in agents and skills running on text their file no longer has.

    Not in `DISPATCH_PREFLIGHT_CHECKS`: an outdated sentence is worth reporting
    and never worth parking every stage for, as with `check_threshold_audit`.
    """
    del workspace, repo_root
    drifted = drifted_prompts(session)
    stale = [prompt for prompt in drifted if not prompt.owners]
    owned = "; ".join(
        f"{prompt.name} (edited by {', '.join(prompt.owners)})"
        for prompt in drifted
        if prompt.owners
    )
    aside = f" Differ from their file by a person's edit, and left alone: {owned}." if owned else ""
    if not stale:
        return DoctorFinding(
            check=DoctorCheck.LIVE_PROMPTS_CURRENT,
            status=DoctorStatus.PASS,
            finding=f"Every live prompt nobody edited matches its file.{aside}",
        )
    named = "; ".join(f"{prompt.name} (agent_context/{prompt.file})" for prompt in stale)
    return DoctorFinding(
        check=DoctorCheck.LIVE_PROMPTS_CURRENT,
        status=DoctorStatus.FAIL,
        finding=f"{len(stale)} live prompt(s) are not what their file says: {named}.{aside}",
        remediation=(
            "If a migration that refreshes them has landed, restart the server to run it. "
            "Otherwise write one in server/loregarden/db/versions/: `refresh_role_from_seed` "
            "for an agent, `resync_skill` for a skill."
        ),
    )
