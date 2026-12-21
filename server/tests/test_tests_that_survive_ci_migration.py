"""The roles that write tests carry "Tests that survive CI", once migrated."""

from __future__ import annotations

from loregarden.agents.registry import AGENTS
from loregarden.db.versions import tests_that_survive_ci_in_roles as migration
from loregarden.models.domain import StudioAgent, StudioAgentVersion
from loregarden.services.studio_service import seed_builtin_agents
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body


def test_every_test_writing_seed_carries_the_section_verbatim():
    """A seed without it would put a fresh install back where this started."""
    missing = [
        slug
        for slug in migration.SLUGS
        if migration.SECTION not in seed_body(AGENTS[slug]["role_file"])
    ]
    assert missing == []


def test_the_section_goes_before_the_outcome_section_or_at_the_end():
    with_outcome = migration.with_section(f"Intro.\n\n{migration.BEFORE}\n\nReport.\n")
    assert with_outcome.index(migration.HEADING) < with_outcome.index(migration.BEFORE)
    assert with_outcome.endswith(f"{migration.BEFORE}\n\nReport.\n")
    assert migration.with_section("Intro.\n").endswith(migration.SECTION)
    assert migration.with_section(with_outcome) == with_outcome


def test_each_live_role_gains_it_once_keeping_a_persons_edit(isolated_db):
    edited = "A person's own Studio edit, with no outcome section."
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        agents = {
            agent.slug: agent
            for agent in session.exec(
                select(StudioAgent).where(StudioAgent.slug.in_(migration.SLUGS))
            )
        }
        agents["test_breaker"].role_body = edited
        for slug in ("test_designer", "backend_implementer"):
            agents[slug].role_body = agents[slug].role_body.replace(migration.SECTION, "")
        session.add_all(agents.values())
        session.commit()
        before = {slug: agent.version for slug, agent in agents.items()}

    with isolated_db.begin() as conn:
        migration.m_tests_that_survive_ci_in_roles(conn)
        migration.m_tests_that_survive_ci_in_roles(conn)

    with Session(isolated_db) as session:
        for slug in migration.SLUGS:
            agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
            assert agent.role_body.count(migration.HEADING) == 1, slug
            assert agent.version == before[slug] + 1, slug
            snapshot = session.exec(
                select(StudioAgentVersion).where(
                    StudioAgentVersion.agent_id == agent.id,
                    StudioAgentVersion.version == agent.version,
                )
            ).one()
            assert snapshot.created_by == "migration"
        breaker = session.exec(select(StudioAgent).where(StudioAgent.slug == "test_breaker")).one()
        assert breaker.role_body == f"{edited}\n\n{migration.SECTION}"
