"""The doctor check that a live prompt nobody edited matches its file."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.db.versions.resync_verification_brief import (
    SKILL_SLUG,
    m_resync_verification_brief,
)
from loregarden.models.domain import (
    DoctorCheck,
    DoctorStatus,
    Skill,
    SkillVersion,
    StudioAgent,
    StudioAgentVersion,
    Workspace,
)
from loregarden.services.doctor import CHECKS, DISPATCH_PREFLIGHT_CHECKS
from loregarden.services.doctor_live_prompts import check_live_prompts_current
from loregarden.services.skill_service import seed_builtin_skills
from loregarden.services.studio_service import seed_builtin_agents
from sqlmodel import Session, select


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        seed_builtin_skills(session)
        yield session


def _check(session: Session):
    return check_live_prompts_current(session, Workspace(slug="w", name="w"), Path("/nowhere"))


def _age_agent(session: Session, slug: str = "learning") -> StudioAgent:
    agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
    agent.role_body = "Read project_board/CHECKPOINTS.md"
    session.add(agent)
    session.commit()
    return agent


def _age_skill(session: Session) -> Skill:
    skill = session.exec(select(Skill).where(Skill.slug == SKILL_SLUG)).one()
    skill.body = "an older brief"
    session.add(skill)
    session.commit()
    return skill


def test_freshly_seeded_prompts_pass(session):
    finding = _check(session)
    assert finding.status is DoctorStatus.PASS, finding.finding
    assert "left alone" not in finding.finding


def test_a_stale_role_fails_and_names_its_file(session):
    _age_agent(session)
    finding = _check(session)
    assert finding.status is DoctorStatus.FAIL
    assert "agent learning (agent_context/agents/9_learning/learning_v1.md)" in finding.finding
    assert "refresh_role_from_seed" in finding.remediation


def test_a_stale_skill_fails_until_its_migration_runs(session, isolated_db):
    _age_skill(session)
    assert f"skill {SKILL_SLUG}" in _check(session).finding
    session.commit()
    with isolated_db.begin() as conn:
        m_resync_verification_brief(conn)
        m_resync_verification_brief(conn)
    session.expire_all()
    assert _check(session).status is DoctorStatus.PASS


def test_a_person_s_edits_are_named_and_pass(session):
    agent, skill = _age_agent(session), _age_skill(session)
    session.add(
        StudioAgentVersion(id=str(uuid4()), agent_id=agent.id, version=99, created_by="jacob")
    )
    session.add(SkillVersion(id=str(uuid4()), skill_id=skill.id, version=99, created_by="jacob"))
    session.commit()
    finding = _check(session)
    assert finding.status is DoctorStatus.PASS
    assert "agent learning (edited by jacob)" in finding.finding
    assert f"skill {SKILL_SLUG} (edited by jacob)" in finding.finding


def test_an_operator_s_own_agent_is_not_stale(session):
    agent = _age_agent(session)
    agent.built_in = False
    session.add(agent)
    session.commit()
    finding = _check(session)
    assert finding.status is DoctorStatus.PASS
    assert "agent learning (edited by the operator)" in finding.finding


def test_a_person_s_edit_does_not_hide_a_stale_prompt(session):
    skill = _age_skill(session)
    session.add(SkillVersion(id=str(uuid4()), skill_id=skill.id, version=99, created_by="jacob"))
    session.commit()
    _age_agent(session)
    finding = _check(session)
    assert finding.status is DoctorStatus.FAIL
    assert finding.finding.startswith("1 live prompt(s)")


def test_it_runs_on_demand_and_never_parks_a_dispatch():
    assert CHECKS[DoctorCheck.LIVE_PROMPTS_CURRENT] is check_live_prompts_current
    assert DoctorCheck.LIVE_PROMPTS_CURRENT not in DISPATCH_PREFLIGHT_CHECKS
