"""`test_designer`, `test_breaker` and `ticket_scoper` carry their outcome section again."""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import stage_outcome_restored as migration
from loregarden.db.versions import tests_that_survive_ci_in_roles as survive
from loregarden.models.domain import StudioAgent, StudioAgentVersion
from loregarden.services.studio_service import seed_builtin_agents
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body


def test_each_seed_ends_with_the_section_verbatim():
    """The migration's copy is the seeds' text, so a reseed and a migrated row agree."""
    for slug in migration.SLUGS:
        assert seed_body(AGENTS[slug]["role_file"]).rstrip().endswith(migration.SECTION.rstrip())


def test_a_person_edited_body_gets_it_back_once_at_the_end(isolated_db):
    edited = "A person's own Studio edit, with no outcome section."
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        agents = list(
            session.exec(select(StudioAgent).where(StudioAgent.slug.in_(migration.SLUGS)))
        )
        for agent in agents:
            agent.role_body = edited
        session.add_all(agents)
        session.commit()
        before = {agent.slug: agent.version for agent in agents}

    with isolated_db.begin() as conn:
        survive.m_tests_that_survive_ci_in_roles(conn)
        migration.m_stage_outcome_restored(conn)
        migration.m_stage_outcome_restored(conn)

    with Session(isolated_db) as session:
        for slug in migration.SLUGS:
            agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
            ci_section = f"{survive.SECTION}\n" if slug in survive.SLUGS else ""
            assert agent.role_body == f"{edited}\n\n{ci_section}{migration.SECTION}", slug
            assert agent.version == before[slug] + 1 + bool(ci_section), slug
            snapshot = session.exec(
                select(StudioAgentVersion).where(
                    StudioAgentVersion.agent_id == agent.id,
                    StudioAgentVersion.version == agent.version,
                )
            ).one()
            assert snapshot.created_by == "migration"
            assert migration.MIGRATION_ID in snapshot.change_note


def test_a_body_that_has_the_section_is_left_alone():
    body = f"Intro.\n\n{migration.SECTION}"
    assert migration.with_section(body) == body
