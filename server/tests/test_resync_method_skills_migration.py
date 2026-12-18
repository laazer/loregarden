"""20261217_resync_method_skills: the live rows read what the files say.

The point of the resync is the `fix-churn` hand-off, so each test asserts the
row an agent or the `/` menu reads carries it, not merely that a write happened.
"""

from __future__ import annotations

import json

import pytest
from loregarden.db.versions.resync_method_skills import (
    RESYNCED_SKILLS,
    m_resync_method_skills,
)
from loregarden.services.skill_service import parse_skill_markdown, skill_seed_root
from sqlalchemy import text


def _file(slug: str):
    path = skill_seed_root() / slug / "SKILL.md"
    return parse_skill_markdown(slug, path.read_text(encoding="utf-8"))


@pytest.fixture
def stale_rows(isolated_db):
    """Both skills as the live database held them: an old body, version 2 for
    absorb-adapt with its agent-run author, version 1 for vulcan."""
    with isolated_db.begin() as conn:
        conn.execute(text("DELETE FROM skills WHERE slug IN ('absorb-adapt', 'vulcan')"))
        for slug, authors in (
            ("absorb-adapt", ["migration", "lg-milestone-that-718"]),
            ("vulcan", ["migration"]),
        ):
            conn.execute(
                text(
                    "INSERT INTO skills (id, slug, name, description, body, "
                    "required_capabilities_json, version, built_in, created_at, updated_at) "
                    "VALUES (:id, :slug, :slug, 'old', 'old body', '[]', :v, 1, "
                    "'2026-08-09', '2026-08-09')"
                ),
                {"id": f"skill-{slug}", "slug": slug, "v": len(authors)},
            )
            for index, author in enumerate(authors, start=1):
                conn.execute(
                    text(
                        "INSERT INTO skill_versions (id, skill_id, version, snapshot_json, "
                        "created_by, change_note, created_at) VALUES (:id, :skill, :v, '{}', "
                        ":by, '', '2026-08-09')"
                    ),
                    {"id": f"{slug}-v{index}", "skill": f"skill-{slug}", "v": index, "by": author},
                )
    return isolated_db


def _row(conn, slug: str):
    return conn.execute(
        text("SELECT body, description, version FROM skills WHERE slug = :s"), {"s": slug}
    ).fetchone()


def test_both_rows_take_their_files_and_hand_off_to_fix_churn(stale_rows):
    with stale_rows.begin() as conn:
        m_resync_method_skills(conn)
        for slug in RESYNCED_SKILLS:
            body, description, version = _row(conn, slug)
            parsed = _file(slug)
            assert body == parsed.body
            assert description == parsed.description
            assert "`fix-churn`" in body[:3000], f"{slug}'s hand-off is past the prompt cap"
            latest = conn.execute(
                text(
                    "SELECT version, created_by, snapshot_json FROM skill_versions "
                    "WHERE skill_id = :i ORDER BY version DESC LIMIT 1"
                ),
                {"i": f"skill-{slug}"},
            ).fetchone()
            assert latest[0] == version
            assert latest[1] == "migration"
            assert json.loads(latest[2])["body"] == parsed.body


def test_a_second_run_writes_nothing(stale_rows):
    with stale_rows.begin() as conn:
        m_resync_method_skills(conn)
        before = [_row(conn, slug)[2] for slug in RESYNCED_SKILLS]
        m_resync_method_skills(conn)
        assert [_row(conn, slug)[2] for slug in RESYNCED_SKILLS] == before


def test_a_person_edited_row_is_left_as_written(stale_rows, caplog):
    with stale_rows.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO skill_versions (id, skill_id, version, snapshot_json, created_by, "
                "change_note, created_at) VALUES ('vulcan-v2', 'skill-vulcan', 2, '{}', "
                "'operator', '', '2026-12-01')"
            )
        )
        m_resync_method_skills(conn)
        assert _row(conn, "vulcan")[0] == "old body"
        assert _row(conn, "absorb-adapt")[0] == _file("absorb-adapt").body
    assert "skill 'vulcan' carries edits by operator" in caplog.text


def test_an_unseeded_skill_is_left_to_the_seed(isolated_db):
    with isolated_db.begin() as conn:
        conn.execute(text("DELETE FROM skills WHERE slug IN ('absorb-adapt', 'vulcan')"))
        m_resync_method_skills(conn)
        assert _row(conn, "vulcan") is None
