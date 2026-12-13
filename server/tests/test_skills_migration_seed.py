"""R5: every skill seed the skills migration would copy is actually copyable.

`_seed_builtin_skills_for_migration` (`loregarden/db/migrations_skills.py:101`)
walks `settings.seed_context_dir / SKILL_SEED_SUBDIR`, validates each child
directory's name as a slug, reads its `SKILL.md`, and inserts the parsed body.
Every failure along that walk is a `logger.warning` and a `continue`: a
directory whose `SKILL.md` is missing, unreadable, or parses to an empty body is
skipped, the migration is recorded as applied, and the skill never reaches the
install.

So the walk is repeated here over the same directory the migration reads, and
every skipped-silently case is a failure instead. NO SLUG IS PINNED BY NAME: the
assertion is over whatever the seed tree holds, so a skill added to it is covered
by existing, and a skill whose directory is renamed is not a false green.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.db.migrations_skills import SKILL_SEED_SUBDIR
from loregarden.services.skill_service import parse_skill_markdown, validate_skill_slug
from tests.role_refresh_helpers import seed_path

#: A floor, so a walk that matches nothing cannot pass every assertion below on
#: an empty list. Deliberately far under the real count: the number that matters
#: is "more than a couple", not a census this test would then have to maintain.
SEED_SKILL_FLOOR = 5


def _seed_skill_dirs() -> list[Path]:
    """The child directories of the seed skills root whose names validate as slugs.

    The migration's own filter, in the migration's own order: `sorted` by name,
    non-directories skipped, and a name `validate_skill_slug` rejects skipped.
    A directory the migration would skip is not this test's business — a
    directory it would TRY to seed is.
    """
    root = seed_path(SKILL_SEED_SUBDIR)
    if not root.is_dir():
        return []
    kept: list[Path] = []
    for child in sorted(root.iterdir(), key=lambda path: path.name):
        if not child.is_dir():
            continue
        try:
            validate_skill_slug(child.name)
        except ValueError:
            continue
        kept.append(child)
    return kept


def test_the_directory_the_migration_walks_exists_and_is_not_empty():
    """Mutant: point `SKILL_SEED_SUBDIR` at a directory that does not ship.

    The migration warns and returns on a missing root, seeding nothing at all,
    and every per-skill assertion below would then be parametrized over an
    empty list and pass. The floor is what stops that.
    """
    assert seed_path(SKILL_SEED_SUBDIR).is_dir(), (
        f"{seed_path(SKILL_SEED_SUBDIR)} is not a directory, so the skills migration seeds "
        "nothing and only logs about it"
    )
    found = _seed_skill_dirs()
    assert len(found) >= SEED_SKILL_FLOOR, [path.name for path in found]


@pytest.mark.parametrize("skill_dir", _seed_skill_dirs(), ids=lambda path: path.name)
def test_each_seed_skill_has_a_skill_md_that_parses_to_a_non_empty_body(skill_dir: Path):
    """R5. The three silent skips of the migration's walk, as three failures.

    Missing file, unreadable bytes, and a body that parses empty are separate
    `continue`s in the migration and are separate assertions here, because a
    single "it loaded" check cannot say which of the three happened.
    """
    skill_md = skill_dir / "SKILL.md"
    assert skill_md.is_file(), f"{skill_dir.name} has no SKILL.md, so the migration skips it"
    markdown = skill_md.read_text(encoding="utf-8")
    parsed = parse_skill_markdown(markdown, slug=skill_dir.name)
    assert parsed.body.strip(), (
        f"{skill_dir.name}'s SKILL.md parses to an empty body, so the migration skips it "
        "after reading it"
    )


def test_the_subdir_constant_is_the_one_the_migration_reads():
    """R5. Mutant: add `SKILL_SEED_SUBDIR` and leave the literal at :102 in place.

    The constant exists so one statement can name both this migration and the
    seed read — which is what the tightened census predicate requires. A
    constant nothing uses satisfies the predicate and asserts about a path the
    migration does not read, which is the same vacuous green this whole guard
    family exists to stop. So the migration's own source is checked for the
    literal, and the walk is re-rooted through the constant.
    """
    from loregarden.db import migrations_skills

    source = Path(migrations_skills.__file__).read_text(encoding="utf-8")

    assert SKILL_SEED_SUBDIR == "skills", SKILL_SEED_SUBDIR
    assert "seed_context_dir / SKILL_SEED_SUBDIR" in source, (
        "migrations_skills.py still builds its seed root from a literal, so the constant "
        "this test reads is not the path the migration walks"
    )
    assert 'seed_context_dir / "skills"' not in source, (
        "the seed root is still built from the literal as well, so there are two copies of "
        "the subdirectory name and they can drift"
    )
