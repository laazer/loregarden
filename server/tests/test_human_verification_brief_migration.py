"""Migration 0115: the brief skill is seeded, and the two askers point at it.

The link is the load-bearing part. A common asset reaches an agent only when its
role body says to read it, so a skill file on disk with no reference from
`visual_qa` / `ac_gatekeeper` is a document nobody opens. The guard is the same
one 0100 established: an operator's edited agent keeps its text.
"""

from __future__ import annotations

import logging

from loregarden.db.migrations_human_verification import (
    REFRESH_ROLE_FILES,
    SKILL_SLUG,
    m_human_verification_brief,
)
from loregarden.services.skill_service import parse_skill_markdown
from sqlalchemy import text
from tests.role_refresh_helpers import seed_body, seed_path

SKILL_PATH = "agent_context/skills/human-verification-brief/SKILL.md"


def _seed_agent(conn, *, slug: str, version: int, creators: list[str]) -> None:
    conn.execute(
        text(
            "INSERT INTO studio_agents (id, slug, name, description, role_body, "
            "default_model, timeout, default_skill, mcp_enabled, mcp_tools_json, "
            "gate_checks_json, handoff_checks_json, tool_grants_json, version, built_in, "
            "created_at, updated_at) VALUES (:id, :slug, :slug, '', 'old body', "
            "'', 900, '', 1, '[]', '[]', '[]', '{}', :version, 1, "
            "'2026-01-01', '2026-01-01')"
        ),
        {"id": f"agent-{slug}", "slug": slug, "version": version},
    )
    for index, creator in enumerate(creators, start=1):
        conn.execute(
            text(
                "INSERT INTO studio_agent_versions (id, agent_id, version, snapshot_json, "
                "created_by, change_note, created_at) VALUES (:id, :agent, :v, '{}', "
                ":by, '', '2026-01-01')"
            ),
            {"id": f"{slug}-v{index}", "agent": f"agent-{slug}", "v": index, "by": creator},
        )


def _agent_row(conn, slug: str):
    return conn.execute(
        text("SELECT version, role_body FROM studio_agents WHERE slug = :s"), {"s": slug}
    ).fetchone()


def _skill_rows(conn):
    return conn.execute(
        text("SELECT id, name, description, body, built_in FROM skills WHERE slug = :s"),
        {"s": SKILL_SLUG},
    ).fetchall()


class TestTheSkillIsSeeded:
    def test_the_row_arrives_with_its_frontmatter(self, isolated_db):
        with isolated_db.begin() as conn:
            m_human_verification_brief(conn)
            rows = _skill_rows(conn)
        assert len(rows) == 1
        _, name, description, body, built_in = rows[0]
        assert name == SKILL_SLUG
        assert description.strip()
        assert body.strip()
        assert built_in

    def test_a_restorable_version_is_recorded(self, isolated_db):
        with isolated_db.begin() as conn:
            m_human_verification_brief(conn)
            skill_id = _skill_rows(conn)[0][0]
            versions = conn.execute(
                text("SELECT version, created_by FROM skill_versions WHERE skill_id = :i"),
                {"i": skill_id},
            ).fetchall()
        assert versions == [(1, "migration")]

    def test_running_twice_does_not_duplicate_or_overwrite(self, isolated_db):
        with isolated_db.begin() as conn:
            m_human_verification_brief(conn)
            conn.execute(
                text("UPDATE skills SET body = 'operator text' WHERE slug = :s"),
                {"s": SKILL_SLUG},
            )
            m_human_verification_brief(conn)
            rows = _skill_rows(conn)
        assert len(rows) == 1
        assert rows[0][3] == "operator text"


class TestTheAskersPointAtIt:
    def test_both_role_bodies_are_refreshed_and_reference_the_skill(self, isolated_db):
        with isolated_db.begin() as conn:
            for slug in REFRESH_ROLE_FILES:
                _seed_agent(conn, slug=slug, version=1, creators=["seed"])
            m_human_verification_brief(conn)
            rows = {slug: _agent_row(conn, slug) for slug in REFRESH_ROLE_FILES}
        for slug, row in rows.items():
            assert row[0] == 2, slug
            assert SKILL_PATH in row[1], slug

    def test_an_edited_agent_keeps_its_text(self, isolated_db):
        with isolated_db.begin() as conn:
            _seed_agent(conn, slug="visual_qa", version=3, creators=["seed", "studio-ui"])
            m_human_verification_brief(conn)
            row = _agent_row(conn, "visual_qa")
        assert row == (3, "old body")

    def test_a_missing_agent_row_is_not_an_error(self, isolated_db, caplog):
        with caplog.at_level(logging.INFO, logger="loregarden.db.migrations_human_verification"):
            with isolated_db.begin() as conn:
                m_human_verification_brief(conn)
                rows = conn.execute(text("SELECT slug FROM studio_agents")).fetchall()
        assert rows == []
        assert caplog.records


class TestTheSeedsItCopies:
    """R4. BOTH seeds this migration reads, asserted about the real files.

    0116 copies two different kinds of seed, and neither had an assertion:

    * `settings.seed_context_dir / role_file` for each entry in
      `REFRESH_ROLE_FILES` (`migrations_human_verification.py:141`), declined on
      a missing or empty file at `:143` and `:147`; and
    * `settings.seed_context_dir / 'skills' / SKILL_SLUG / 'SKILL.md'` (`:56`),
      declined on a missing file at `:57` and on a body that parses empty at
      `:62`.

    Every one of those four declines is a `logger.warning` and a `return`, so a
    seed that stops shipping leaves the skill unseeded and the roles unrefreshed
    with the migration recorded as applied. The tests above cannot catch it:
    they assert about rows the migration wrote, and on a missing seed there is no
    row to be wrong — `test_the_row_arrives_with_its_frontmatter` fails on a
    length of 0 and says nothing about which file is gone.

    Each asserting statement names a symbol imported from the migration in the
    SAME statement as the seed read, which is what the tightened census
    predicate in `tests/test_migration_seed_dir.py` requires.
    """

    def test_every_refreshed_role_file_has_a_non_empty_seed_body(self):
        assert all(seed_body(role_file).strip() for role_file in REFRESH_ROLE_FILES.values()), (
            "a file in REFRESH_ROLE_FILES is missing or empty under "
            f"settings.seed_context_dir: {sorted(REFRESH_ROLE_FILES.values())}"
        )

    def test_the_skill_seed_exists_where_the_migration_looks_for_it(self):
        assert (seed_path("skills") / SKILL_SLUG / "SKILL.md").is_file(), (
            f"{seed_path('skills') / SKILL_SLUG / 'SKILL.md'} is missing, so 0116 seeds no "
            "skill row and only logs about it"
        )

    def test_the_skill_seed_parses_to_a_non_empty_body(self):
        """Mutant: ship a SKILL.md that is frontmatter and nothing else.

        Existence is not enough — the migration declines on `not
        parsed.body.strip()`, so the file can be present and the seeding still a
        no-op. The body is parsed the same way the migration parses it.
        """
        parsed = parse_skill_markdown(
            (seed_path("skills") / SKILL_SLUG / "SKILL.md").read_text(encoding="utf-8"),
            slug=SKILL_SLUG,
        )
        assert parsed.body.strip(), f"{SKILL_SLUG}'s seed parses to an empty body"
