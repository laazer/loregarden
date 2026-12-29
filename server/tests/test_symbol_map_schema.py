"""The symbol map's schema, enums and migrations (lg-code-knowledge-281).

Split from `test_symbol_map.py` when the content store
(`20261208_symbol_map_contents`) pushed it past the 2,500-line cap. The
fixtures are the shared ones in `tests/symbol_map_repos.py`.
"""

from __future__ import annotations

from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions import symbol_map as symbol_map_migration
from loregarden.db.versions import symbol_map_contents as contents_migration
from loregarden.db.versions import symbol_map_fingerprint as fingerprint_migration
from loregarden.db.versions import symbol_map_refresh as refresh_migration
from loregarden.models.domain import (
    ExtractorTier,
    Freshness,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
    SymbolMapContent,
    SymbolMapFile,
    SymbolMapPartition,
    SymbolMapSymbol,
)
from sqlalchemy import inspect, text
from tests.symbol_map_repos import migrated_engine_fixture  # noqa: F401 - fixture by name


def _indexes(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {
            row[1]
            for row in conn.execute(text(f"PRAGMA index_list({table})"))
            if not row[1].startswith("sqlite_autoindex")
        }


def _columns(engine, table: str) -> dict[str, str]:
    with engine.connect() as conn:
        return {row[1]: row[2] for row in conn.execute(text(f"PRAGMA table_info({table})"))}


# ==========================================================================
# R1 / AC1.1-AC1.4 — schema, enums, migration
# ==========================================================================

#: What 281's own migration builds. Its tables were retired by
#: `20261208_symbol_map_contents`, but the migration is applied in every live
#: database and still runs first on a fresh one, so it is still tested as
#: written.
EXPECTED_INDEXES = {
    "symbol_map_partitions": {"uq_symbol_map_partition"},
    "symbol_map_files": {"uq_symbol_map_file_path"},
    "symbol_map_symbols": {
        "ix_symbol_map_symbol_name",
        "ix_symbol_map_symbol_qname",
        "ix_symbol_map_symbol_file",
    },
}

MODELS_BY_TABLE = {
    "symbol_map_partitions": SymbolMapPartition,
    "symbol_map_contents": SymbolMapContent,
    "symbol_map_checkout_files": SymbolMapFile,
    "symbol_map_content_symbols": SymbolMapSymbol,
}


def _migrate_everything(engine) -> None:
    """Every symbol map migration, in order: what a live database ends up with."""
    with engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
        fingerprint_migration.m_symbol_map_fingerprint(conn)
        refresh_migration.m_symbol_map_refresh(conn)
        contents_migration.m_symbol_map_contents(conn)


def _declared_constraint_names(model) -> set[str]:
    declared = getattr(model, "__table_args__", ())
    return {name for name in (getattr(arg, "name", None) for arg in declared) if name}


def test_the_migration_builds_all_three_tables_and_exactly_five_named_indexes(migrated_engine):
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    built = {table: _indexes(migrated_engine, table) for table in EXPECTED_INDEXES}

    assert built == EXPECTED_INDEXES
    assert sum(len(names) for names in built.values()) == 5


def test_the_models_index_set_equals_the_migrations_index_set(migrated_engine):
    """AC3 wants equality, not containment: a model index the migration never
    builds exists in every test database and in no live one, so the query it
    was declared for is a table scan only in production.

    Every migration runs, because the equality is over what a live database
    actually ends up with: 368 added the fingerprint index in its own module,
    and `20261208_symbol_map_contents` replaced the file and symbol tables."""
    _migrate_everything(migrated_engine)

    declared = {
        name for model in MODELS_BY_TABLE.values() for name in _declared_constraint_names(model)
    }
    built = {name for table in MODELS_BY_TABLE for name in _indexes(migrated_engine, table)}

    assert declared == built
    assert "ix_symbol_map_content_symbol_fingerprint" in built
    assert {"symbol_map_files", "symbol_map_symbols"}.isdisjoint(
        inspect(migrated_engine).get_table_names()
    )


def test_running_the_migration_twice_is_a_no_op(migrated_engine):
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
    before = {t: _indexes(migrated_engine, t) for t in EXPECTED_INDEXES}
    before_columns = {t: _columns(migrated_engine, t) for t in EXPECTED_INDEXES}

    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    assert {t: _indexes(migrated_engine, t) for t in EXPECTED_INDEXES} == before
    assert {t: _columns(migrated_engine, t) for t in EXPECTED_INDEXES} == before_columns


def test_a_partial_build_is_completed_rather_than_failed(migrated_engine):
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
    with migrated_engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_symbol_map_symbol_name"))

    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    assert "ix_symbol_map_symbol_name" in _indexes(migrated_engine, "symbol_map_symbols")


def test_the_migration_is_registered_once_after_the_code_signals_migration():
    """281's schema migration is registered exactly once, after the one it
    follows. The id is permanent: the database records it, and renaming it
    runs the body again under the new name.

    lg-code-knowledge-368 appends `20261118_symbol_map_fingerprint` beside it,
    for the same reason and under the same rule.

    lg-code-knowledge-284 appends `20261118_symbol_map_refresh` beside it.
    That one is its own ticket's test (`test_symbol_map_refresh.py` asserts it
    is registered AFTER this one, which is the ordering that matters); what
    this test owns is that 281's id is still there, still once, and still in
    the right place.
    """
    ids = [mid for mid, _ in MIGRATIONS]

    assert ids.count("20261117_symbol_map") == 1, "exactly one id for 281's schema"
    assert ids.index("20261117_symbol_map") > ids.index("20261116_code_signals")


def test_the_symbol_set_is_relational_and_carries_no_source_text(migrated_engine):
    """AC2: a row per symbol, and none of the columns the ticket rules out. A
    JSON blob makes both primary operations a deserialize-and-scan.

    368 added `fingerprint` — a 36-character scheme-prefixed digest, not source
    text — and deliberately did NOT add `end_line`: `ast.unparse` needs no
    extent, so the row stays as narrow as 281 left it plus one key. The
    content store moved the symbols under a content key and kept them as
    narrow."""
    _migrate_everything(migrated_engine)

    for table in MODELS_BY_TABLE:
        columns = _columns(migrated_engine, table)
        assert columns, table
        assert not any(name.endswith("_json") for name in columns), table
        declared_types = {(kind or "").upper() for kind in columns.values()}
        assert not any("JSON" in kind or "BLOB" in kind for kind in declared_types), table

    symbols = _columns(migrated_engine, "symbol_map_content_symbols")
    assert set(symbols) == {
        "id",
        "content_id",
        "name",
        "qualified_name",
        "kind",
        "line",
        "parent",
        "fingerprint",
    }
    for forbidden in ("source", "body", "text", "end_line", "content_hash"):
        assert forbidden not in symbols


def test_the_partition_records_the_sha_it_was_built_from(migrated_engine):
    """AC4: `head_sha` beside the identity, keyed UNIQUE(workspace, identity)."""
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    partitions = _columns(migrated_engine, "symbol_map_partitions")

    assert {"workspace_id", "checkout_identity", "checkout_root", "head_sha", "built_at"} <= set(
        partitions
    )


def test_every_enum_has_exactly_the_members_the_spec_names():
    assert {member.value for member in SymbolKind} == {
        "class",
        "function",
        "method",
        "constant",
        "interface",
        "type_alias",
        "enum",
        "variable",
    }
    assert {member.value for member in SourceLanguage} == {
        "python",
        "typescript",
        "tsx",
        "other",
    }
    assert {member.value for member in ExtractorTier} == {"python_ast", "regex_fallback"}
    assert {member.value for member in ParseStatus} == {
        "parsed",
        "unsupported_language",
        "parse_failed",
    }
    # Six, not the four 281 shipped. lg-code-knowledge-1149 adds two on the
    # BUILD-STATE axis `building` occupies — a refresh whose handler never ran
    # is classified by the next writer rather than pinning every later read at
    # `building` forever. The COMPARISON axis is still four-valued, and a dirty
    # working tree is still not a member of it
    # (`symbol_map_enums.py`, `test_verified_locations_grep.py:286-290`).
    assert {member.value for member in Freshness} == {
        "matches",
        "sha_mismatch",
        "no_partition",
        "building",
        "interrupted",
        "interrupted_after_publishing",
    }
