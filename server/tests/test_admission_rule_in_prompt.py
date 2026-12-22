"""The rule-admission paragraph of `absorb-adapt` reaches an agent given the skill.

An agent reads a skill through `skill_prompt_block`, which keeps the first
`SKILL_PROMPT_CAP` characters; a rule past them reaches only a reader of the file.
"""

from __future__ import annotations

import pytest
from loregarden.db.versions.admission_rule_in_prompt import m_admission_rule_in_prompt
from loregarden.services.skill_service import parse_skill_markdown, skill_seed_root
from loregarden.skills.registry import skill_prompt_block
from sqlalchemy import text

ADMISSION = "only when the\nsame mistake repeats or a review catches it"
ONE_SESSION_HOMES = (
    "loregarden_append_learning",
    "loregarden_append_checkpoint",
    "the commit message",
)


def _body() -> str:
    path = skill_seed_root() / "absorb-adapt" / "SKILL.md"
    return parse_skill_markdown("absorb-adapt", path.read_text(encoding="utf-8")).body


def _rendered(body: str) -> str:
    return "\n".join(skill_prompt_block("absorb-adapt", body))


def test_the_admission_rule_and_its_alternatives_are_inside_the_prompt():
    rendered = _rendered(_body())
    assert ADMISSION in rendered
    for home in ONE_SESSION_HOMES:
        assert home in rendered, f"{home} is past the prompt cap"


@pytest.fixture
def stale_row(isolated_db):
    """absorb-adapt as the live database held it after the first resync."""
    with isolated_db.begin() as conn:
        conn.execute(text("DELETE FROM skills WHERE slug = 'absorb-adapt'"))
        conn.execute(
            text(
                "INSERT INTO skills (id, slug, name, description, body, "
                "required_capabilities_json, version, built_in, created_at, updated_at) "
                "VALUES ('skill-absorb-adapt', 'absorb-adapt', 'absorb-adapt', 'old', "
                "'old body', '[]', 1, 1, '2026-12-21', '2026-12-21')"
            )
        )
    return isolated_db


def test_the_live_row_takes_the_body_with_the_rule_inside_the_prompt(stale_row):
    with stale_row.begin() as conn:
        m_admission_rule_in_prompt(conn)
        body = conn.execute(
            text("SELECT body FROM skills WHERE slug = 'absorb-adapt'")
        ).scalar_one()
    assert body == _body()
    assert ADMISSION in _rendered(body)
