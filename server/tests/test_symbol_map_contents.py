"""The symbol map stores each extraction once, however many checkouts name it.

Before the content store every seeded worktree carried its own copy of every
symbol row: 2,205,279 rows on live, 112,542 of them distinct.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions import symbol_map as symbol_map_migration
from loregarden.db.versions import symbol_map_contents as contents_migration
from loregarden.db.versions import symbol_map_fingerprint as fingerprint_migration
from loregarden.db.versions import symbol_map_refresh as refresh_migration
from loregarden.models.domain import (
    ExtractorTier,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
    SymbolMapContent,
    SymbolMapPartition,
    SymbolMapSymbol,
    Workspace,
)
from loregarden.services.invariants import Violation, run_invariant
from loregarden.services.symbol_map import (
    build_symbol_map,
    definitions_for,
    refresh_symbol_map,
)
from loregarden.services.symbol_map import contents as contents_module
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.contents import (
    UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED,
    content_key,
    unreferenced_contents,
)
from loregarden.services.symbol_map.idle_partitions import retire_idle_partitions
from loregarden.services.symbol_map.partitions import delete_partition
from loregarden.services.symbol_map.values import ExtractedSymbol, FileExtraction
from sqlalchemy import func, inspect
from sqlmodel import Session, select
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    BETA_REWRITTEN,
    _commit,
    _write,
    file_rows,
    migrated_engine_fixture,
    other_workspace_fixture,
    refresh_repo_fixture,
    same_commit_checkouts_fixture,
    session_fixture,
    symbol_rows,
    workspace_fixture,
)

PACKAGE_ROOT = Path(contents_module.__file__).parent


def _partition(session: Session, workspace_id: str, root: Path) -> SymbolMapPartition:
    return session.exec(
        select(SymbolMapPartition).where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity == identify(root),
        )
    ).one()


def _count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def _shape(session: Session, partition_id: str) -> set[tuple[str, str, int, str]]:
    files = {row.id: row.path for row in file_rows(session, partition_id).values()}
    return {
        (files[row.file_id], row.qualified_name, row.line, row.fingerprint)
        for row in symbol_rows(session, partition_id)
    }


# -- sharing ---------------------------------------------------------------------


def test_two_builds_of_one_commit_store_each_symbol_once(session, workspace, same_commit_checkouts):
    first, second = same_commit_checkouts
    build_symbol_map(session, workspace.id, first)
    symbols, stored = _count(session, SymbolMapSymbol), _count(session, SymbolMapContent)

    build_symbol_map(session, workspace.id, second)

    assert (_count(session, SymbolMapSymbol), _count(session, SymbolMapContent)) == (
        symbols,
        stored,
    )
    one, two = (_partition(session, workspace.id, root).id for root in (first, second))
    assert _shape(session, one) == _shape(session, two) != set()


def test_a_seeded_checkout_copies_no_symbol_row(session, workspace, same_commit_checkouts):
    first, second = same_commit_checkouts
    build_symbol_map(session, workspace.id, first)
    symbols = _count(session, SymbolMapSymbol)

    report = refresh_symbol_map(session, workspace.id, second)

    assert report.seeded is True
    assert _count(session, SymbolMapSymbol) == symbols
    found = definitions_for(session, workspace.id, second, "alpha").rows
    assert [location.path for location in found] == ["pkg/alpha.py"]


def test_files_with_one_extraction_share_one_content(session, workspace, refresh_repo):
    """`README.md` and the empty `pkg/__init__.py` each hold no symbol, but
    their language differs, so they differ; two unsupported files do not."""
    _write(refresh_repo, "NOTES.md", "# notes\n")
    _commit(refresh_repo, "docs: a second unsupported file")
    build_symbol_map(session, workspace.id, refresh_repo)
    rows = file_rows(session, _partition(session, workspace.id, refresh_repo).id)

    assert rows["README.md"].content_id == rows["NOTES.md"].content_id
    assert rows["README.md"].content_id != rows["pkg/__init__.py"].content_id
    assert len({row.content_id for row in rows.values()}) == len(rows) - 1


# -- every writer that drops file rows releases what it dropped ---------------------


def test_every_writer_that_drops_file_rows_drops_the_contents_it_released(
    session, workspace, other_workspace, refresh_repo
):
    """Each writer, driven for real, leaves no content that nothing names.

    The second workspace's partition is a bystander holding the ORIGINAL
    contents, so a writer that dropped a content still in use would fail the
    bystander's shape rather than pass by leaving rubbish.
    """
    build_symbol_map(session, other_workspace.id, refresh_repo)
    bystander = _partition(session, other_workspace.id, refresh_repo).id
    bystander_shape = _shape(session, bystander)
    build_symbol_map(session, workspace.id, refresh_repo)

    # The incremental refresh: one path rewritten, one deleted.
    _write(refresh_repo, "pkg/beta.py", BETA_REWRITTEN)
    (refresh_repo / "pkg" / "gamma.py").unlink()
    _commit(refresh_repo, "feat: rewrite beta, drop gamma")
    refresh_symbol_map(session, workspace.id, refresh_repo)
    assert unreferenced_contents(session) == []

    # The bystander kept the originals through that refresh.
    assert _shape(session, bystander) == bystander_shape != set()

    # The full rebuild, after the bystander lets go of the originals.
    delete_partition(session, session.get(SymbolMapPartition, bystander))
    assert unreferenced_contents(session) == []
    _write(refresh_repo, "pkg/beta.py", "def beta():\n    return 3\n")
    _commit(refresh_repo, "feat: beta again")
    build_symbol_map(session, workspace.id, refresh_repo)
    assert unreferenced_contents(session) == []
    assert "pkg/gamma.py" not in file_rows(
        session, _partition(session, workspace.id, refresh_repo).id
    )

    # The partition delete, the retirement sweeps' only path.
    delete_partition(session, _partition(session, workspace.id, refresh_repo))
    assert unreferenced_contents(session) == []
    assert _count(session, SymbolMapContent) == 0
    assert _count(session, SymbolMapSymbol) == 0


def test_a_released_content_another_checkout_names_is_kept(
    session, workspace, same_commit_checkouts
):
    first, second = same_commit_checkouts
    build_symbol_map(session, workspace.id, first)
    build_symbol_map(session, workspace.id, second)
    kept = _partition(session, workspace.id, second).id
    before = _shape(session, kept)

    delete_partition(session, _partition(session, workspace.id, first))

    assert _shape(session, kept) == before != set()
    assert unreferenced_contents(session) == []


def _calls(tree: ast.AST, attribute: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)  # py-org: allow-isinstance - walking a foreign AST
        and getattr(node.func, "attr", getattr(node.func, "id", None)) == attribute
    ]


def test_every_function_that_releases_file_rows_also_drops_unreferenced_contents():
    """The enumeration half: a new writer that deletes file rows and forgets
    the contents it released is caught here before the invariant catches it
    on live. `delete(SymbolMapFile)` is written in exactly one place."""
    #: A releaser that hands its ids back, mapped to the caller that drops them.
    hands_back = {"store.py:_drop_paths": "store.py:apply_extractions"}
    functions: dict[str, ast.FunctionDef] = {}
    for module in sorted(PACKAGE_ROOT.glob("*.py")):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):  # py-org: allow-isinstance - AST walk
                functions[f"{module.name}:{node.name}"] = node
    releasing = {
        name
        for name, function in functions.items()
        if name != "contents.py:release_files" and _calls(function, "release_files")
    }

    assert releasing == {
        "store.py:apply_extractions",
        "store.py:_drop_paths",
        "partitions.py:delete_partition",
    }
    for name in releasing:
        dropper = functions[hands_back.get(name, name)]
        assert _calls(dropper, "drop_unreferenced"), name
    deleting = [
        module.name
        for module in PACKAGE_ROOT.glob("*.py")
        if "delete(SymbolMapFile)" in module.read_text(encoding="utf-8")
    ]
    assert deleting == ["contents.py"]


def test_the_idle_sweep_releases_what_it_retires(session, workspace, same_commit_checkouts):
    first, second = same_commit_checkouts
    build_symbol_map(session, workspace.id, first)
    build_symbol_map(session, workspace.id, second)
    stale = _partition(session, workspace.id, second)
    stale.built_at = stale.built_at.replace(year=stale.built_at.year - 1)
    session.add(stale)
    session.commit()
    violation = Violation(subject_id=stale.id, ticket_id=None, entered_at=None, detail="idle")

    assert retire_idle_partitions(session, [violation]) == 1
    assert unreferenced_contents(session) == []


# -- the re-entry invariant ------------------------------------------------------


def test_the_invariant_removes_a_content_nothing_names(session, workspace, refresh_repo):
    build_symbol_map(session, workspace.id, refresh_repo)
    named = _count(session, SymbolMapContent)
    session.add(
        SymbolMapContent(
            id="f" * 64,
            language=SourceLanguage.PYTHON,
            extractor_tier=ExtractorTier.PYTHON_AST,
            parse_status=ParseStatus.PARSED,
        )
    )
    session.flush()
    session.add(
        SymbolMapSymbol(
            content_id="f" * 64,
            name="lost",
            qualified_name="lost",
            kind=SymbolKind.FUNCTION,
            line=1,
        )
    )
    session.commit()

    check = run_invariant(session, UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED)

    assert (check.found, check.repaired) == (1, 1)
    assert _count(session, SymbolMapContent) == named
    assert session.exec(select(SymbolMapSymbol).where(SymbolMapSymbol.name == "lost")).all() == []


# -- the key -----------------------------------------------------------------------

_BASE = FileExtraction(
    language=SourceLanguage.PYTHON,
    extractor_tier=ExtractorTier.PYTHON_AST,
    parse_status=ParseStatus.PARSED,
    symbols=[
        ExtractedSymbol(
            name="f",
            qualified_name="pkg.f",
            kind=SymbolKind.FUNCTION,
            line=1,
            parent="",
            fingerprint="sym1:" + "0" * 32,
        )
    ],
)

_FILE_CHANGES = {
    "language": SourceLanguage.TYPESCRIPT,
    "extractor_tier": ExtractorTier.REGEX_FALLBACK,
    "parse_status": ParseStatus.PARSE_FAILED,
    "parse_error": "boom",
}
_SYMBOL_CHANGES = {
    "name": "g",
    "qualified_name": "pkg.g",
    "kind": SymbolKind.CLASS,
    "line": 2,
    "parent": "C",
    "fingerprint": "sym1:" + "1" * 32,
}


def test_equal_extractions_share_a_key():
    assert content_key(_BASE) == content_key(
        dataclasses.replace(_BASE, symbols=list(_BASE.symbols))
    )


@pytest.mark.parametrize("field", sorted(_FILE_CHANGES))
def test_every_stored_file_field_changes_the_key(field):
    assert content_key(dataclasses.replace(_BASE, **{field: _FILE_CHANGES[field]})) != content_key(
        _BASE
    )


@pytest.mark.parametrize("field", sorted(_SYMBOL_CHANGES))
def test_every_stored_symbol_field_changes_the_key(field):
    changed = dataclasses.replace(_BASE.symbols[0], **{field: _SYMBOL_CHANGES[field]})
    assert content_key(dataclasses.replace(_BASE, symbols=[changed])) != content_key(_BASE)


def test_the_key_covers_every_stored_column():
    """A column added to the content or its symbols, and not to the key, would
    let two different extractions share one row."""
    stored = {name for name in SymbolMapContent.model_fields if name != "id"} | {
        name for name in SymbolMapSymbol.model_fields if name not in {"id", "content_id"}
    }
    assert stored == set(_FILE_CHANGES) | set(_SYMBOL_CHANGES)


# -- the migration ---------------------------------------------------------------


def _old_shape_with_a_partition(engine) -> None:
    with Session(engine) as setup:
        setup.add(Workspace(id="w", slug="contents", name="contents", repo_path=""))
        setup.commit()
    with engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
        fingerprint_migration.m_symbol_map_fingerprint(conn)
        refresh_migration.m_symbol_map_refresh(conn)
        conn.exec_driver_sql(
            "INSERT INTO symbol_map_partitions "
            "(id, workspace_id, checkout_identity, checkout_root, head_sha, built_at) "
            "VALUES ('p', 'w', 'i', '/tmp/x', 'sha', '2026-12-01T00:00:00')"
        )
        conn.exec_driver_sql(
            "INSERT INTO symbol_map_files "
            "(id, partition_id, path, language, extractor_tier, parse_status, "
            "parse_error, indexed_sha, index_built_at) "
            "VALUES ('f', 'p', 'a.py', 'python', 'python_ast', 'parsed', '', 'sha', "
            "'2026-12-01T00:00:00')"
        )
        conn.exec_driver_sql(
            "INSERT INTO symbol_map_symbols "
            "(id, file_id, partition_id, name, qualified_name, kind, line, parent, fingerprint) "
            "VALUES ('s', 'f', 'p', 'old', 'a.old', 'function', 1, '', '')"
        )


def test_the_migration_retires_the_old_tables_and_the_partitions_they_described(
    migrated_engine,
):
    """A partition kept without its rows would read MATCHES with no symbols: a
    confident NOT-FOUND for every name. Dropped, it reads absent and rebuilds."""
    _old_shape_with_a_partition(migrated_engine)

    with migrated_engine.begin() as conn:
        contents_migration.m_symbol_map_contents(conn)

    tables = set(inspect(migrated_engine).get_table_names())
    assert {"symbol_map_files", "symbol_map_symbols"}.isdisjoint(tables)
    assert {"symbol_map_contents", "symbol_map_checkout_files", "symbol_map_content_symbols"} <= (
        tables
    )
    with migrated_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM symbol_map_partitions").scalar() == 0


def test_a_second_run_of_the_migration_keeps_partitions_built_since(migrated_engine):
    _old_shape_with_a_partition(migrated_engine)
    with migrated_engine.begin() as conn:
        contents_migration.m_symbol_map_contents(conn)
        conn.exec_driver_sql(
            "INSERT INTO symbol_map_partitions "
            "(id, workspace_id, checkout_identity, checkout_root, head_sha, built_at) "
            "VALUES ('rebuilt', 'w', 'i', '/tmp/x', 'sha', '2026-12-08T00:00:00')"
        )

    with migrated_engine.begin() as conn:
        contents_migration.m_symbol_map_contents(conn)

    with migrated_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT id FROM symbol_map_partitions").scalars().all() == [
            "rebuilt"
        ]


def test_the_migration_is_registered_once_after_its_parent():
    ids = [mid for mid, _ in MIGRATIONS]

    assert ids.count("20261208_symbol_map_contents") == 1
    assert ids.index("20261208_symbol_map_contents") > ids.index("20261118_symbol_map_fingerprint")


def test_contents_are_stored_before_the_symbols_that_reference_them(session):
    """The keys are plain strings, so the unit of work cannot order the two inserts."""
    keys = contents_module.write_contents(session, [_BASE])

    assert {type(row) for row in session.new} == {SymbolMapSymbol}
    assert set(keys.values()) == {content_key(_BASE)}
