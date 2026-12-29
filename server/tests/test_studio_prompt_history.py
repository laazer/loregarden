"""Restoring a saved version never erases a prompt, and an edit that is gone stops counting."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.migrations_role_refresh import refresh_role_from_seed, role_editors
from loregarden.db.prompt_file_step import PromptTable, record_matches
from loregarden.db.versions.resync_method_skills import skill_editors
from loregarden.db.versions.studio_prompt_history import m_studio_prompt_history
from loregarden.models.domain import (
    Skill,
    SkillVersion,
    StudioAgent,
    StudioAgentUpdate,
    StudioAgentVersion,
)
from loregarden.services.seed import seed_database
from loregarden.services.studio_service import StudioService, VersionHasNoPrompt
from sqlmodel import Session, col, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

SLUG = "gatekeeper"
ROLE_FILE = str(AGENTS[SLUG]["role_file"])


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        yield session


def _agent(session: Session, slug: str = SLUG) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def _version(session: Session, agent: StudioAgent, version: int, by: str, **snapshot) -> None:
    session.add(
        StudioAgentVersion(
            id=str(uuid4()),
            agent_id=agent.id,
            version=version,
            created_by=by,
            snapshot_json=json.dumps({"slug": agent.slug, "name": agent.name, **snapshot}),
        )
    )


def _saved_prompts(session: Session, agent: StudioAgent) -> dict[int, str | None]:
    rows = session.exec(
        select(StudioAgentVersion)
        .where(StudioAgentVersion.agent_id == agent.id)
        .order_by(col(StudioAgentVersion.version))
    ).all()
    return {row.version: json.loads(row.snapshot_json).get("role_body") for row in rows}


def _editors(session: Session, agent: StudioAgent) -> set[str]:
    return role_editors(session.connection(), agent.id)


def test_a_refresh_saves_the_prompt_it_wrote(isolated_db):
    marker = "blocked_kind"
    with Session(isolated_db) as session:
        strip_role_marker(session, SLUG, marker)
    with isolated_db.begin() as conn:
        assert refresh_role_from_seed(
            conn, migration_id="t", slug=SLUG, role_file=ROLE_FILE, marker=marker
        )
    with Session(isolated_db) as session:
        agent = _agent(session)
        assert _saved_prompts(session, agent)[agent.version] == seed_body(ROLE_FILE)
        StudioService(session).restore_agent_version(SLUG, agent.version)
        assert _agent(session).role_body == seed_body(ROLE_FILE)


def test_the_repair_fills_only_what_is_known(session):
    agent = _agent(session)
    _version(session, agent, 2, "migration")  # followed by another migration: unknowable
    _version(session, agent, 3, "migration")  # followed by a tool-list save, which kept it
    _version(session, agent, 4, "reconcile", role_body="as of v3")
    _version(session, agent, 5, "studio-ui", role_body="a person's")
    _version(session, agent, 6, "migration")  # the current version: the row has it
    agent.version, agent.role_body = 6, "live"
    session.add(agent)
    session.commit()

    m_studio_prompt_history(session.connection())
    m_studio_prompt_history(session.connection())
    session.commit()

    saved = _saved_prompts(session, agent)
    assert {v: saved[v] for v in range(2, 7)} == {
        2: None,
        3: "as of v3",
        4: "as of v3",
        5: "a person's",
        6: "live",
    }


def test_restoring_a_version_with_no_prompt_is_refused(client, db_session):
    agent = _agent(db_session)
    before, version = agent.role_body, agent.version
    _version(db_session, agent, 90, "migration")
    db_session.commit()

    with pytest.raises(VersionHasNoPrompt):
        StudioService(db_session).restore_agent_version(SLUG, 90)
    response = client.post(f"/api/studio/agents/{SLUG}/versions/90/restore")

    assert response.status_code == 409
    assert "without its prompt" in response.json()["detail"]
    db_session.expire_all()
    assert (_agent(db_session).role_body, _agent(db_session).version) == (before, version)


def test_an_edit_counts_until_the_prompt_matches_its_file_again(session):
    agent = _agent(session)
    assert _editors(session, agent) == set()

    service = StudioService(session)
    service.update_agent(SLUG, StudioAgentUpdate(role_body=agent.role_body + "\nMine."))
    assert _editors(session, agent) == {"studio-ui"}

    service.update_agent(SLUG, StudioAgentUpdate(role_body=seed_body(ROLE_FILE)))
    assert _editors(session, agent) == set()


def test_an_old_edit_no_longer_blocks_a_refresh_when_the_file_moves_on(session, isolated_db):
    """The seven agents: edited once, back in step, and skipped ever since."""
    agent = _agent(session)
    old_file_text = "The role as its file read before.\n"
    agent.role_body = old_file_text
    _version(session, agent, 90, "studio-ui", role_body=old_file_text)
    session.add(agent)
    session.commit()

    def refresh() -> bool:
        with isolated_db.begin() as conn:
            return refresh_role_from_seed(
                conn, migration_id="t", slug=SLUG, role_file=ROLE_FILE, marker="blocked_kind"
            )

    assert not refresh(), "never seen matching its file, so the edit still counts"
    session.expire_all()
    record_matches(session.connection(), PromptTable.AGENTS, {SLUG: old_file_text})
    session.commit()
    assert refresh()
    session.expire_all()
    assert _agent(session).role_body == seed_body(ROLE_FILE)


@pytest.mark.parametrize("old_file_text", ["No protocol named.\n", "memory_protocol_v1.md\n"])
def test_changing_a_setting_does_not_change_the_prompt(session, old_file_text):
    """The editor sends the whole agent back as it was shown: trimmed, or with the preamble."""
    agent = _agent(session)
    agent.role_body = old_file_text
    session.add(agent)
    session.flush()
    record_matches(session.connection(), PromptTable.AGENTS, {SLUG: old_file_text})
    _version(session, agent, 90, "studio-ui", role_body=old_file_text)
    session.commit()
    service = StudioService(session)
    shown = service.get_agent(SLUG).role_body
    assert shown != old_file_text

    service.update_agent(SLUG, StudioAgentUpdate(role_body=shown, timeout=1234))

    agent = _agent(session)
    assert (agent.role_body, agent.timeout) == (old_file_text, 1234)
    assert _editors(session, agent) == set()


def test_startup_records_matching_skills_too(session):
    skill = session.exec(select(Skill).where(Skill.slug == "autopilot")).one()
    session.add(SkillVersion(id=str(uuid4()), skill_id=skill.id, version=90, created_by="jacob"))
    session.commit()
    assert skill_editors(session.connection(), skill.id) == []

    skill.body += "\nMine."
    session.add(skill)
    session.commit()
    assert skill_editors(session.connection(), skill.id) == ["jacob"]
