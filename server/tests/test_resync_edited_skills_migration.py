"""The live autopilot and reference-survey rows read what their files say, edits kept."""

from __future__ import annotations

import os
import subprocess
from uuid import uuid4

import pytest
from loregarden.db.versions.resync_edited_skills import (
    SUPERSEDED_BODIES,
    m_resync_edited_skills,
)
from loregarden.models.domain import Skill, SkillVersion
from loregarden.services.rework_feedback import REWORK_FEEDBACK_KIND
from loregarden.services.skill_service import parse_skill_markdown, seed_builtin_skills
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.role_refresh_helpers import seed_body

#: slug -> (the commit whose file the live row held, who wrote that version)
LIVE = {
    "autopilot": ("c8abbd728d", "retarget-pr-139"),
    "reference-survey": ("1a0df8b970", "studio-ui"),
}


def _file_body(slug: str) -> str:
    return parse_skill_markdown(slug, seed_body(f"skills/{slug}/SKILL.md")).body


def _old_body(slug: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    old = subprocess.run(
        ["git", "show", f"{LIVE[slug][0]}:agent_context/skills/{slug}/SKILL.md"],
        cwd=OWN_CHECKOUT_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return parse_skill_markdown(slug, old).body


def _skill(session: Session, slug: str) -> Skill:
    return session.exec(select(Skill).where(Skill.slug == slug)).one()


def _migrate_from(engine, slug: str, body: str) -> Skill:
    """The row after migrating twice from `body`, last written by its live author."""
    with Session(engine) as session:
        seed_builtin_skills(session)
        skill = _skill(session, slug)
        skill.body, skill.version = body, 2
        session.add(skill)
        session.add(
            SkillVersion(id=str(uuid4()), skill_id=skill.id, version=2, created_by=LIVE[slug][1])
        )
        session.commit()
    with engine.begin() as conn:
        m_resync_edited_skills(conn)
        m_resync_edited_skills(conn)
    with Session(engine) as session:
        return _skill(session, slug)


@pytest.mark.parametrize("slug", SUPERSEDED_BODIES)
def test_the_older_revision_is_replaced_once(isolated_db, slug, caplog):
    skill = _migrate_from(isolated_db, slug, _old_body(slug))
    assert skill.body == _file_body(slug)
    assert skill.version == 3
    assert "left as written" not in caplog.text, "the second run found a current row"


@pytest.mark.parametrize("slug", SUPERSEDED_BODIES)
def test_an_edit_made_since_is_left_alone(isolated_db, slug):
    edited = _old_body(slug) + "\nA line a person added.\n"
    skill = _migrate_from(isolated_db, slug, edited)
    assert skill.body == edited
    assert skill.version == 2


def test_autopilot_names_the_kind_the_ledger_writes():
    assert f"`kind='{REWORK_FEEDBACK_KIND.value}'`" in _file_body("autopilot")
