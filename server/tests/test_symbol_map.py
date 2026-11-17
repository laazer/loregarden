"""Per-workspace symbol map: line-numbered, sha-stamped, no LLM.

Ticket lg-code-knowledge-281, specification artifact
`590d5c54-a782-407b-85bd-e1b6b285070f`, requirements R1-R7. The package under
test is `loregarden.services.symbol_map`; it does not exist until the implement
stage, so every test in this file is red (indeed, a collection error) until
then. That is what this stage produces.

**Every repository used by a test is built by a fixture, never in a test
body.** A broken setup inside a test body fails in the call phase and is
indistinguishable from a healthy failure. The fixture shape follows
`tests/test_code_signals.py`, which is this ticket's placement precedent in
every other respect too (lg-code-knowledge-299).

`run_git` is used rather than bare `subprocess` so an ambient `GIT_DIR` from a
hook context cannot rebind a fixture repo to the checkout the hook fired for.

The real-checkout half of the suite — the git-cleanliness delta and the AC11
measurement — lives in `test_symbol_map_on_this_repo.py`, so the fast tests
here stay `tmp_path`-only and the selection graph stays honest about what the
slow one costs.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions import symbol_map as symbol_map_migration
from loregarden.models.domain import (
    ExtractorTier,
    Freshness,
    InvariantReentry,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
    SymbolMapFile,
    SymbolMapPartition,
    SymbolMapSymbol,
    Workspace,
)
from loregarden.services import symbol_map as symbol_map_package
from loregarden.services.git_subprocess import run_git
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.symbol_map import (
    InterpreterTooOldError,
    build_symbol_map,
    definitions_for,
    map_freshness,
    outline_for,
    suggest_names,
)
from loregarden.services.symbol_map import extract as extract_module
from loregarden.services.symbol_map import partitions as partitions_module
from loregarden.services.symbol_map import sources as sources_module
from loregarden.services.symbol_map import store as store_module
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.extract import extract
from loregarden.services.symbol_map.sources import detect, head_sha, tracked_files
from sqlalchemy import event, text
from sqlmodel import Session, SQLModel, create_engine, select
from tests.import_scan import imported_names

PACKAGE_ROOT = Path(sources_module.__file__).parent


# --------------------------------------------------------------------------
# Repository scaffolding. Used only by fixtures.
# --------------------------------------------------------------------------


def _git(root: Path, *args: str, check: bool = True):
    """One git command in *root*, with git's repo-binding env vars scrubbed."""
    return run_git(list(args), cwd=root, check=check, capture_output=True, text=True)


def _init(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Fixture")
    _git(root, "config", "user.email", "fixture@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    return root


def _write(root: Path, rel: str, body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


def _write_bytes(root: Path, rel: str, body: bytes) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)


def _commit(root: Path, message: str) -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD").stdout.strip()


#: One module holding every Python shape R3.4 names, at lines this test pins.
#: Line numbers are asserted by `PYTHON_EXPECTED` below; keep the two in step.
PY_MODULE = '''\
"""A fixture module."""

MODULE_CONSTANT = 1
ANNOTATED: int = 2
FIRST, SECOND = 3, 4


class Widget:
    CLASS_LEVEL = 5

    def render(self):
        def nested_helper():
            return 1

        return nested_helper()

    async def fetch(self):
        return None


def render():
    return "a free function with a method's name"


async def amain():
    return None
'''

#: (name, kind, line, parent) for every row PY_MODULE must produce, and for
#: nothing else. `CLASS_LEVEL`, `nested_helper`, `FIRST` and `SECOND` are
#: deliberately absent (R3.4, assumption A6).
PYTHON_EXPECTED = {
    ("MODULE_CONSTANT", SymbolKind.CONSTANT, 3, ""),
    ("ANNOTATED", SymbolKind.CONSTANT, 4, ""),
    ("Widget", SymbolKind.CLASS, 8, ""),
    ("render", SymbolKind.METHOD, 11, "Widget"),
    ("fetch", SymbolKind.METHOD, 17, "Widget"),
    ("render", SymbolKind.FUNCTION, 21, ""),
    ("amain", SymbolKind.FUNCTION, 25, ""),
}

TS_MODULE = """\
import { thing } from "./thing";

export function makeThing(): number {
  const localOnly = 1;
  return localOnly;
}

export const MAX_RETRIES = 3;

export const useThing = () => thing;

export class Engine {
  start() {
    return 1;
  }
}

export interface Shape {
  kind: string;
}

export type Alias = Shape | null;

export enum Mode {
  Fast,
}

declare function ambient(): void;
"""

#: (name, kind, line) for TS_MODULE. `localOnly` is indented, so it is not a
#: declaration this tier claims; `start` is a class method, which 281 does not
#: extract at all (R4.1 constraint, deferred to 386).
TS_EXPECTED = {
    ("makeThing", SymbolKind.FUNCTION, 3),
    ("MAX_RETRIES", SymbolKind.CONSTANT, 8),
    ("useThing", SymbolKind.VARIABLE, 10),
    ("Engine", SymbolKind.CLASS, 12),
    ("Shape", SymbolKind.INTERFACE, 18),
    ("Alias", SymbolKind.TYPE_ALIAS, 22),
    ("Mode", SymbolKind.ENUM, 24),
    ("ambient", SymbolKind.FUNCTION, 28),
}

BARREL_MODULE = """\
export { Engine } from "./engine";
export * from "./shapes";
export { default as Thing } from "./thing";
"""

OVERLOAD_MODULE = """\
export function parse(input: string): number;
export function parse(input: number): number;
export function parse(input: string | number): number {
  return Number(input);
}
"""

TSX_MODULE = """\
export function Thing({ label }: { label: string }) {
  return <span>{label}</span>;
}
"""


# --------------------------------------------------------------------------
# Fixtures: one repository shape per behaviour under test.
# --------------------------------------------------------------------------


@pytest.fixture(name="mapped_repo")
def mapped_repo_fixture(tmp_path: Path) -> Path:
    """Every supported and unsupported shape in one tracked tree."""
    root = _init(tmp_path / "mapped")
    _write(root, "pkg/__init__.py", "")
    _write(root, "pkg/widget.py", PY_MODULE)
    _write(root, "pkg/other.py", "def render():\n    return 2\n")
    _write(root, "web/module.ts", TS_MODULE)
    _write(root, "web/index.ts", BARREL_MODULE)
    _write(root, "web/overloads.ts", OVERLOAD_MODULE)
    _write(root, "web/Thing.tsx", TSX_MODULE)
    _write(root, "README.md", "# fixture\n")
    _write_bytes(root, "assets/blob.bin", bytes(range(256)))
    _commit(root, "feat: the mapped tree")
    return root


@pytest.fixture(name="broken_repo")
def broken_repo_fixture(tmp_path: Path) -> Path:
    """One good module and one `.py` that `ast.parse` cannot read.

    It has to be written here rather than taken from the checkout: verified at
    HEAD a4d45f9f8f, no real file in `server/loregarden` fails to parse under
    the 3.11 this suite runs on.
    """
    root = _init(tmp_path / "broken")
    _write(root, "good.py", "def good():\n    return 1\n")
    _write(root, "bad.py", "def oops(:\n")
    _write_bytes(root, "undecodable.ts", b"export const A = 1;\n\xff\xfe not utf-8\n")
    _commit(root, "feat: one of each failure")
    return root


@pytest.fixture(name="unreadable_repo")
def unreadable_repo_fixture(tmp_path: Path) -> Path:
    """An unsupported path the process is not permitted to read.

    R3.3 says a file of language OTHER is never opened. Permission is the only
    way to assert "never opened" without reaching inside the implementation:
    a build that opens it either raises or records PARSE_FAILED, and a build
    that honours the rule records UNSUPPORTED_LANGUAGE and never notices.
    """
    root = _init(tmp_path / "unreadable")
    _write(root, "keep.py", "def keep():\n    return 1\n")
    _write_bytes(root, "secret.bin", b"\x00\x01\x02")
    _commit(root, "feat: an unreadable blob")
    (root / "secret.bin").chmod(0o000)
    yield root
    (root / "secret.bin").chmod(0o644)


@pytest.fixture(name="suggest_repo")
def suggest_repo_fixture(tmp_path: Path) -> Path:
    """Names spread over lengths 1..30, so R5.5's window has something to drop.

    The query in the test is 20 characters, whose lossless window is
    [ceil(3*20/7), floor(7*20/3)] = [9, 46]; the eight names shorter than nine
    characters are the ones the SQL must never fetch.
    """
    root = _init(tmp_path / "suggest")
    lines = [f"def {'a' * n}():\n    return {n}\n" for n in range(1, 31)]
    lines.append("def calculate_total_price():\n    return 0\n")
    _write(root, "names.py", "\n".join(lines))
    _commit(root, "feat: a spread of name lengths")
    return root


@pytest.fixture(name="worktree_pair")
def worktree_pair_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """A primary checkout and a linked worktree at a different sha.

    The worktree's copy of `pkg/widget.py` has two extra lines at the top, so
    every symbol in it sits two lines lower than in the primary. A build that
    walked `Workspace.repo_path` instead of the root it was handed would store
    the primary's numbers under the worktree's identity — R2's named risk, and
    the one failure the sha stamp exists to prevent.
    """
    primary = _init(tmp_path / "primary")
    _write(primary, "pkg/widget.py", PY_MODULE)
    _commit(primary, "feat: primary")

    linked = tmp_path / "linked"
    _git(primary, "worktree", "add", "-q", "-b", "side", str(linked))
    _write(linked, "pkg/widget.py", "# shifted\n# shifted\n" + PY_MODULE)
    _commit(linked, "feat: shift every line by two")

    return primary, linked


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session: Session) -> Workspace:
    ws = Workspace(slug="symbols", name="symbols", repo_path="")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="other_workspace")
def other_workspace_fixture(session: Session) -> Workspace:
    ws = Workspace(slug="bystander", name="bystander", repo_path="")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="migrated_engine")
def migrated_engine_fixture(tmp_path: Path):
    """A database with every table except the three this ticket adds."""
    engine = create_engine(f"sqlite:///{tmp_path / 'migrate.db'}")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS symbol_map_symbols"))
        conn.execute(text("DROP TABLE IF EXISTS symbol_map_files"))
        conn.execute(text("DROP TABLE IF EXISTS symbol_map_partitions"))
    return engine


@pytest.fixture(name="recorded_sql")
def recorded_sql_fixture(session: Session):
    """Every statement the engine executes, so AC5.5 can measure rather than
    assert in prose that `suggest_names` does not fetch the whole map."""
    statements: list[tuple[str, object]] = []
    engine = session.get_bind()

    def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    yield statements
    event.remove(engine, "before_cursor_execute", record)


# --------------------------------------------------------------------------
# Small readers over the stored rows.
# --------------------------------------------------------------------------


def _partition(session: Session, workspace_id: str, root: Path) -> SymbolMapPartition:
    return session.exec(
        select(SymbolMapPartition).where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity == identify(root),
        )
    ).one()


def _file_rows(session: Session, partition_id: str) -> dict[str, SymbolMapFile]:
    rows = session.exec(
        select(SymbolMapFile).where(SymbolMapFile.partition_id == partition_id)
    ).all()
    return {row.path: row for row in rows}


def _symbol_rows(session: Session, partition_id: str) -> list[SymbolMapSymbol]:
    return list(
        session.exec(
            select(SymbolMapSymbol).where(SymbolMapSymbol.partition_id == partition_id)
        ).all()
    )


def _symbols_in(session: Session, partition_id: str, path: str) -> list[SymbolMapSymbol]:
    file_row = _file_rows(session, partition_id)[path]
    return sorted(
        (row for row in _symbol_rows(session, partition_id) if row.file_id == file_row.id),
        key=lambda row: row.line,
    )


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


def _package_modules() -> list[Path]:
    return sorted(PACKAGE_ROOT.glob("*.py"))


def _tree_files(root: Path) -> set[str]:
    return {
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_file() and ".git" not in path.parts
    }


# ==========================================================================
# R1 / AC1.1-AC1.4 — schema, enums, migration
# ==========================================================================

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
    "symbol_map_files": SymbolMapFile,
    "symbol_map_symbols": SymbolMapSymbol,
}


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
    was declared for is a table scan only in production."""
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    declared = {
        name for model in MODELS_BY_TABLE.values() for name in _declared_constraint_names(model)
    }
    built = {name for table in EXPECTED_INDEXES for name in _indexes(migrated_engine, table)}

    assert declared == built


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
    ids = [mid for mid, _ in MIGRATIONS]
    registered = [mid for mid in ids if "symbol_map" in mid]

    assert len(registered) == 1, "exactly one symbol-map migration id"
    assert ids.index(registered[0]) > ids.index("20261116_code_signals")


def test_the_symbol_set_is_relational_and_carries_no_source_text(migrated_engine):
    """AC2: a row per symbol, and none of the four columns the ticket rules
    out. A JSON blob makes both primary operations a deserialize-and-scan."""
    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)

    for table in EXPECTED_INDEXES:
        columns = _columns(migrated_engine, table)
        assert columns, table
        assert not any(name.endswith("_json") for name in columns), table
        declared_types = {(kind or "").upper() for kind in columns.values()}
        assert not any("JSON" in kind or "BLOB" in kind for kind in declared_types), table

    symbols = _columns(migrated_engine, "symbol_map_symbols")
    assert set(symbols) == {
        "id",
        "file_id",
        "partition_id",
        "name",
        "qualified_name",
        "kind",
        "line",
        "parent",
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
    assert {member.value for member in Freshness} == {
        "matches",
        "sha_mismatch",
        "no_partition",
    }


# ==========================================================================
# R2 / AC2.1-AC2.2 — checkout identity
# ==========================================================================


def test_two_checkouts_of_one_repository_get_different_identities(worktree_pair):
    primary, linked = worktree_pair

    assert identify(primary) != identify(linked)


def test_a_symlink_and_its_target_get_the_same_identity(tmp_path):
    """Identity is derived from the resolved realpath, so the same checkout
    reached by two paths is one partition rather than two."""
    real = _init(tmp_path / "real")
    link = tmp_path / "link"
    link.symlink_to(real)

    assert identify(link) == identify(real)


def test_the_identity_is_sixteen_hex_characters(tmp_path):
    assert re.fullmatch(r"[0-9a-f]{16}", identify(_init(tmp_path / "shape")))


def test_the_identity_is_derived_in_exactly_one_module():
    """AC4 / AC2.2. A second derivation is where a correct-looking answer gets
    reported: the two spellings disagree and nothing says which one wrote the
    row."""
    deriving = [
        module.name
        for module in _package_modules()
        if "sha256" in module.read_text(encoding="utf-8")
    ]

    assert deriving == ["checkout_identity.py"]


def test_the_identity_never_consults_a_worktrees_row_or_walks_upwards():
    """The database travels into worktrees, so an identity read out of it
    would travel too and an inherited copy would claim the originating
    checkout's rows. A parent-directory walk hands a nested worktree the
    primary's partition, which is the same bug from the other side."""
    source = (PACKAGE_ROOT / "checkout_identity.py").read_text(encoding="utf-8")

    assert "Worktree" not in source
    assert ".parent" not in source
    for name in imported_names(source):
        assert not name.startswith("sqlmodel")
        assert not name.startswith("sqlalchemy")
        assert not name.startswith("loregarden.models")


# ==========================================================================
# R3 / AC3.1-AC3.5 — source enumeration and Python extraction
# ==========================================================================


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a/b.py", SourceLanguage.PYTHON),
        ("a/b.pyi", SourceLanguage.PYTHON),
        ("a/b.ts", SourceLanguage.TYPESCRIPT),
        ("a/b.tsx", SourceLanguage.TSX),
        ("a/b.md", SourceLanguage.OTHER),
        ("a/b.bin", SourceLanguage.OTHER),
        ("Taskfile", SourceLanguage.OTHER),
    ],
)
def test_the_language_is_decided_by_extension(path, expected):
    assert detect(path) == expected


def test_tracked_files_and_head_sha_read_the_root_they_are_handed(mapped_repo):
    files = tracked_files(mapped_repo)

    assert "pkg/widget.py" in files
    assert "assets/blob.bin" in files
    assert head_sha(mapped_repo) == _git(mapped_repo, "rev-parse", "HEAD").stdout.strip()


def test_an_ambient_git_dir_cannot_redirect_the_enumeration(monkeypatch, mapped_repo, broken_repo):
    """GIT_DIR overrides `cwd`, and this control plane's git runs from hooks.
    An unscrubbed call enumerates the hook's repository and stamps the answer
    with the other repository's HEAD."""
    monkeypatch.setenv("GIT_DIR", str(broken_repo / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(broken_repo))

    assert "pkg/widget.py" in tracked_files(mapped_repo)
    assert "bad.py" not in tracked_files(mapped_repo)
    assert head_sha(mapped_repo) != head_sha(broken_repo)


def test_python_extraction_records_classes_methods_functions_and_constants(
    session, workspace, mapped_repo
):
    """AC6 / AC3.1. Nested functions and class-level assignments are not
    recorded (A6): the ticket names four kinds and a closure is none of them."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = _symbols_in(session, partition.id, "pkg/widget.py")

    assert {(r.name, r.kind, r.line, r.parent) for r in rows} == PYTHON_EXPECTED


def test_a_method_and_a_free_function_of_one_name_stay_distinguishable(
    session, workspace, mapped_repo
):
    """AC6 / AC3.2 — the reason `parent` is on the row at all."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    renders = [r for r in _symbols_in(session, partition.id, "pkg/widget.py") if r.name == "render"]

    assert {(r.kind, r.parent) for r in renders} == {
        (SymbolKind.METHOD, "Widget"),
        (SymbolKind.FUNCTION, ""),
    }


def test_a_python_qualified_name_is_the_dotted_module_path(session, workspace, mapped_repo):
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = {r.name: r for r in _symbols_in(session, partition.id, "pkg/widget.py")}

    assert rows["Widget"].qualified_name == "pkg.widget.Widget"
    assert rows["fetch"].qualified_name == "pkg.widget.Widget.fetch"
    assert rows["amain"].qualified_name == "pkg.widget.amain"


def test_a_package_init_drops_its_trailing_init_from_the_qualified_name(
    session, workspace, tmp_path
):
    root = _init(tmp_path / "initmod")
    _write(root, "pkg/__init__.py", "def boot():\n    return 1\n")
    _commit(root, "feat: a package init")

    build_symbol_map(session, workspace.id, root)
    partition = _partition(session, workspace.id, root)

    assert _symbols_in(session, partition.id, "pkg/__init__.py")[0].qualified_name == "pkg.boot"


def test_a_python_source_with_a_coding_declaration_is_parsed_from_its_bytes(
    session, workspace, tmp_path
):
    """A5: the bytes go to `ast.parse`, which honours PEP 263. `read_text()`
    would guess UTF-8 and report a real module as unparseable."""
    root = _init(tmp_path / "latin")
    _write_bytes(
        root,
        "legacy.py",
        b"# -*- coding: latin-1 -*-\n# caf\xe9\ndef latin_one():\n    return 1\n",
    )
    _commit(root, "feat: latin-1 source")

    report = build_symbol_map(session, workspace.id, root)
    partition = _partition(session, workspace.id, root)

    assert report.parse_failures == 0
    assert _file_rows(session, partition.id)["legacy.py"].parse_status == ParseStatus.PARSED
    assert [r.name for r in _symbols_in(session, partition.id, "legacy.py")] == ["latin_one"]


def test_an_unparseable_supported_file_is_recorded_rather_than_fatal(
    session, workspace, broken_repo
):
    """AC7 / AC3.3: the row says PARSE_FAILED, carries the message, holds no
    symbols, and the rest of the build completes."""
    report = build_symbol_map(session, workspace.id, broken_repo)
    partition = _partition(session, workspace.id, broken_repo)
    rows = _file_rows(session, partition.id)

    assert rows["bad.py"].parse_status == ParseStatus.PARSE_FAILED
    assert rows["bad.py"].parse_error
    assert _symbols_in(session, partition.id, "bad.py") == []
    assert rows["good.py"].parse_status == ParseStatus.PARSED
    assert report.parse_failures == 2  # bad.py and the non-UTF-8 .ts


def test_a_non_utf8_typescript_file_is_a_parse_failure_not_a_crash(session, workspace, broken_repo):
    build_symbol_map(session, workspace.id, broken_repo)
    partition = _partition(session, workspace.id, broken_repo)

    row = _file_rows(session, partition.id)["undecodable.ts"]

    assert row.parse_status == ParseStatus.PARSE_FAILED
    assert row.parse_error


def test_every_tracked_path_gets_a_row_and_an_unsupported_one_holds_no_symbols(
    session, workspace, mapped_repo
):
    """AC7 / AC3.4. Absent from the map and present-but-unsupported must not
    be the same answer; a caller that cannot tell them apart cannot say
    whether the map covers a path at all."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)
    rows = _file_rows(session, partition.id)

    assert set(rows) == set(tracked_files(mapped_repo))

    blob = rows["assets/blob.bin"]
    assert blob.language == SourceLanguage.OTHER
    assert blob.parse_status == ParseStatus.UNSUPPORTED_LANGUAGE
    assert blob.parse_error == ""
    assert _symbols_in(session, partition.id, "assets/blob.bin") == []
    assert rows["README.md"].parse_status == ParseStatus.UNSUPPORTED_LANGUAGE


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root reads a mode-000 file, so the permission cannot prove the rule",
)
def test_an_unsupported_file_is_never_opened(session, workspace, unreadable_repo):
    """R3.3. A build that opens it either raises or records PARSE_FAILED; a
    build that honours the rule never notices the file is unreadable. Not
    reading it is also why a binary path can never raise a decode error."""
    report = build_symbol_map(session, workspace.id, unreadable_repo)
    partition = _partition(session, workspace.id, unreadable_repo)

    assert report.parse_failures == 0
    assert (
        _file_rows(session, partition.id)["secret.bin"].parse_status
        == ParseStatus.UNSUPPORTED_LANGUAGE
    )


def test_the_two_failure_kinds_are_counted_separately_on_the_report(session, workspace, tmp_path):
    """AC7 / AC3.5: 'we could not read it' and 'we do not read this kind' are
    different facts, and one counter for both hides whichever is smaller."""
    root = _init(tmp_path / "counts")
    _write(root, "ok.py", "def ok():\n    return 1\n")
    _write(root, "bad.py", "def oops(:\n")
    _write(root, "notes.md", "# notes\n")
    _write(root, "data.csv", "a,b\n")
    _commit(root, "feat: two of each")

    report = build_symbol_map(session, workspace.id, root)

    assert report.files_seen == 4
    assert report.parse_failures == 1
    assert report.unsupported_files == 2


def test_the_build_refuses_an_interpreter_older_than_the_repo_requires(
    session, workspace, mapped_repo
):
    """AC6 / AC3.7. `ast.parse` is only as new as the interpreter: verified,
    seven files in `server/loregarden` fail under system 3.9 and parse clean
    under 3.11, and this repo's hook scripts run under 3.9. Silently reporting
    a seventh of `services/` as unparseable would make 282's NOT-FOUND a
    confident lie."""
    with mock.patch.object(sys, "version_info", (3, 9, 18, "final", 0)):
        with pytest.raises(InterpreterTooOldError) as raised:
            build_symbol_map(session, workspace.id, mapped_repo)

    assert "3.11" in str(raised.value)


# ==========================================================================
# R4 / AC4.1-AC4.8 — TypeScript, TSX and the tier dispatcher
# ==========================================================================


def test_typescript_declarations_are_extracted_at_their_lines(session, workspace, mapped_repo):
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = _symbols_in(session, partition.id, "web/module.ts")

    assert {(r.name, r.kind, r.line) for r in rows} == TS_EXPECTED


def test_a_typescript_class_method_is_not_claimed_by_the_regex_tier(
    session, workspace, mapped_repo
):
    """Deferred to 386 by R4.1's constraint, and asserted here so the gap is a
    decision rather than an accident. The regex tier cannot bound a class body
    without a parser, and guessing by indentation ships exactly the
    plausible-looking wrongness this map exists to prevent."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    assert "start" not in {r.name for r in _symbols_in(session, partition.id, "web/module.ts")}


def test_a_barrel_contributes_no_symbol(session, workspace, mapped_repo):
    """AC7 / AC4.2. A re-export is not a definition site; matching one returns
    an indistinguishable hit per barrel in the chain and buries the real one."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    assert "web/index.ts" in _file_rows(session, partition.id)
    assert _symbols_in(session, partition.id, "web/index.ts") == []


def test_overload_signatures_collapse_to_the_implementations_line(session, workspace, mapped_repo):
    """AC7 / AC4.3. A caller asking where `parse` is defined wants the body."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = _symbols_in(session, partition.id, "web/overloads.ts")

    assert [(r.name, r.line) for r in rows] == [("parse", 3)]


def test_a_tsx_component_is_extracted(session, workspace, mapped_repo):
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = _symbols_in(session, partition.id, "web/Thing.tsx")

    assert [(r.name, r.kind, r.line) for r in rows] == [("Thing", SymbolKind.FUNCTION, 1)]
    assert _file_rows(session, partition.id)["web/Thing.tsx"].language == SourceLanguage.TSX


def test_a_typescript_qualified_name_is_the_path_hash_name(session, workspace, mapped_repo):
    """AC7 / AC4.5. `#` occurs in neither a TS identifier nor a repo-relative
    path, so the key splits without escaping."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    rows = {r.name: r for r in _symbols_in(session, partition.id, "web/module.ts")}

    assert rows["makeThing"].qualified_name == "web/module.ts#makeThing"


def test_every_typescript_row_is_stamped_regex_fallback(session, workspace, mapped_repo):
    """AC7 / AC4.6. The tier is how a reader tells a 281-era TS node from a
    post-386 one, so 283's brief and 304's envelope can weigh them."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)
    rows = _file_rows(session, partition.id)

    assert rows["web/module.ts"].extractor_tier == ExtractorTier.REGEX_FALLBACK
    assert rows["web/Thing.tsx"].extractor_tier == ExtractorTier.REGEX_FALLBACK
    assert rows["pkg/widget.py"].extractor_tier == ExtractorTier.PYTHON_AST


@pytest.mark.parametrize(
    "name",
    ["MAX_RETRIES", "useThing"],
)
def test_the_all_caps_convention_decides_constant_from_variable(
    session, workspace, mapped_repo, name
):
    """A7: TypeScript's `const` is a binding rule, not a constant-ness claim,
    and the all-caps convention is what a caller searching for a constant
    means. Flagged medium-confidence in the spec; 386 may revisit it."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)
    rows = {r.name: r for r in _symbols_in(session, partition.id, "web/module.ts")}

    expected = SymbolKind.CONSTANT if name.isupper() else SymbolKind.VARIABLE
    assert rows[name].kind == expected


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("a.py", b"def oops(:\n"),
        ("a.py", b""),
        ("a.py", b"\xff\xfe\x00not python"),
        ("a.ts", b"\xff\xfe not utf-8"),
        ("a.ts", b""),
        ("a.bin", b"\x00\x01\x02"),
        ("noext", b"anything"),
    ],
)
def test_extract_answers_for_every_input_and_raises_for_none(path, data):
    """AC7 / AC4.7. `extract` is the pure boundary 386 swaps behind: every
    failure is a `parse_status` on the returned value, never an exception the
    build loop has to know about."""
    result = extract(path, data)

    assert result.parse_status in set(ParseStatus)
    assert isinstance(result.symbols, list)  # py-org: allow-isinstance - shape of a return value


def test_extract_knows_nothing_about_a_session_git_or_the_filesystem():
    """AC12 / AC4.8. The dispatcher is pure; reading happens in the build loop,
    which hands it the path and the bytes."""
    source = Path(extract_module.__file__).read_text(encoding="utf-8")
    imported = imported_names(source)

    for forbidden in (
        "sqlmodel",
        "sqlalchemy",
        "subprocess",
        "os",
        "io",
        "shutil",
        "loregarden.db",
        "loregarden.services.git_subprocess",
    ):
        assert not any(
            name == forbidden or name.startswith(f"{forbidden}.") for name in imported
        ), forbidden

    for forbidden_call in ("open(", ".read_text(", ".read_bytes(", "run_git"):
        assert forbidden_call not in source


# ==========================================================================
# R2, R5 / AC2.3-AC2.5, AC5.1-AC5.9 — the public surface
# ==========================================================================


def test_the_report_counts_match_the_stored_rows_exactly(session, workspace, mapped_repo):
    """AC1 / AC5.1-AC5.2. A count nobody can check against the rows cannot
    tell a working build from a no-op."""
    report = build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)
    files = _file_rows(session, partition.id)

    assert report.files_seen == len(files)
    assert report.symbol_rows == len(_symbol_rows(session, partition.id))
    assert report.unsupported_files == sum(
        1 for row in files.values() if row.parse_status == ParseStatus.UNSUPPORTED_LANGUAGE
    )
    assert report.parse_failures == sum(
        1 for row in files.values() if row.parse_status == ParseStatus.PARSE_FAILED
    )
    assert report.head_sha == head_sha(mapped_repo) == partition.head_sha
    assert report.checkout_identity == identify(mapped_repo) == partition.checkout_identity
    assert report.elapsed_seconds >= 0

    with pytest.raises((AttributeError, TypeError, ValueError)):
        report.files_seen = 0


def test_a_rebuild_replaces_the_partitions_rows_rather_than_accumulating_them(
    session, workspace, mapped_repo
):
    first = build_symbol_map(session, workspace.id, mapped_repo)
    (mapped_repo / "pkg" / "other.py").write_text("def only_one():\n    return 1\n")
    _commit(mapped_repo, "refactor: shrink other.py")

    second = build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)

    assert second.symbol_rows < first.symbol_rows
    assert len(_symbol_rows(session, partition.id)) == second.symbol_rows
    assert len(_file_rows(session, partition.id)) == second.files_seen
    assert len(session.exec(select(SymbolMapPartition)).all()) == 1, (
        "one partition per (workspace, checkout), not one per build"
    )


def test_a_failed_rebuild_leaves_the_previous_partition_intact(session, workspace, mapped_repo):
    """AC2 / AC5.8. Compute the new rows before deleting the old ones. The
    other order turns a transient read failure into a map that is gone."""
    build_symbol_map(session, workspace.id, mapped_repo)
    partition = _partition(session, workspace.id, mapped_repo)
    before = {(r.name, r.line, r.parent) for r in _symbol_rows(session, partition.id)}
    assert before

    calls = {"n": 0}
    real_extract = store_module.extract

    def failing_extract(path: str, data: bytes):
        calls["n"] += 1
        if calls["n"] > 2:
            raise RuntimeError("extraction died midway")
        return real_extract(path, data)

    with mock.patch.object(store_module, "extract", failing_extract):
        with pytest.raises(RuntimeError):
            build_symbol_map(session, workspace.id, mapped_repo)
    session.rollback()

    partition = _partition(session, workspace.id, mapped_repo)
    assert {(r.name, r.line, r.parent) for r in _symbol_rows(session, partition.id)} == before


def test_definitions_for_returns_every_site_ordered_by_path_then_line(
    session, workspace, mapped_repo
):
    """AC8 / AC5.3. Unranked and deterministic: with no edges a ranker would
    ship a constant sort key, which 282 and 283 own instead."""
    build_symbol_map(session, workspace.id, mapped_repo)

    read = definitions_for(session, workspace.id, mapped_repo, "render")

    assert read.freshness == Freshness.MATCHES
    assert [(row.path, row.line, row.kind, row.parent) for row in read.rows] == [
        ("pkg/other.py", 1, SymbolKind.FUNCTION, ""),
        ("pkg/widget.py", 11, SymbolKind.METHOD, "Widget"),
        ("pkg/widget.py", 21, SymbolKind.FUNCTION, ""),
    ]


def test_a_definition_read_does_not_cross_into_another_workspaces_partition(
    session, workspace, other_workspace, mapped_repo
):
    build_symbol_map(session, workspace.id, mapped_repo)

    read = definitions_for(session, other_workspace.id, mapped_repo, "render")

    assert read.freshness == Freshness.NO_PARTITION
    assert read.rows == []


def test_outline_for_returns_one_files_symbols_ordered_by_line(session, workspace, mapped_repo):
    build_symbol_map(session, workspace.id, mapped_repo)

    read = outline_for(session, workspace.id, mapped_repo, "pkg/widget.py")

    assert read.freshness == Freshness.MATCHES
    assert [row.line for row in read.rows] == sorted(line for _, _, line, _ in PYTHON_EXPECTED)
    assert {(row.name, row.kind, row.line, row.parent) for row in read.rows} == PYTHON_EXPECTED


def test_a_symbol_location_carries_its_own_values_rather_than_a_live_row(
    session, workspace, mapped_repo
):
    """A9: a frozen value, so a consumer cannot lazy-load through a closed
    session and get an exception where it expected a line number."""
    build_symbol_map(session, workspace.id, mapped_repo)
    row = outline_for(session, workspace.id, mapped_repo, "pkg/widget.py").rows[0]

    assert row.name and row.qualified_name and row.path
    assert row.extractor_tier == ExtractorTier.PYTHON_AST
    with pytest.raises((AttributeError, TypeError, ValueError)):
        row.line = 0


def test_suggest_names_returns_the_real_name_for_a_misspelling(session, workspace, suggest_repo):
    build_symbol_map(session, workspace.id, suggest_repo)

    read = suggest_names(session, workspace.id, suggest_repo, "calculate_total_pric")

    assert read.freshness == Freshness.MATCHES
    assert "calculate_total_price" in read.rows
    assert len(read.rows) <= 5


def test_suggest_names_honours_its_limit(session, workspace, suggest_repo):
    build_symbol_map(session, workspace.id, suggest_repo)

    read = suggest_names(session, workspace.id, suggest_repo, "aaaaaaaaaaaa", limit=2)

    assert len(read.rows) <= 2


def test_suggest_names_fetches_fewer_names_than_the_partition_holds(
    session, workspace, suggest_repo, recorded_sql
):
    """AC8 / AC5.5. The claim is 'it narrows in SQL and never selects a symbol
    row'; this measures the claim instead of restating it. The window
    [ceil(3L/7), floor(7L/3)] is provably lossless for cutoff 0.6, since
    ratio = 2M/(L+n) <= 2*min(L,n)/(L+n) puts every name outside it below the
    cutoff — so narrowing here cannot drop a suggestion."""
    build_symbol_map(session, workspace.id, suggest_repo)
    partition = _partition(session, workspace.id, suggest_repo)
    distinct_names = (
        session.connection()
        .exec_driver_sql(
            "SELECT COUNT(DISTINCT name) FROM symbol_map_symbols WHERE partition_id = ?",
            (partition.id,),
        )
        .scalar_one()
    )

    recorded_sql.clear()
    suggest_names(session, workspace.id, suggest_repo, "calculate_total_pric")

    over_symbols = [
        (statement, params)
        for statement, params in recorded_sql
        if "symbol_map_symbols" in statement
    ]
    assert len(over_symbols) == 1, over_symbols
    statement, params = over_symbols[0]

    selected = statement.upper().split("FROM")[0]
    assert "*" not in selected
    for column in ("QUALIFIED_NAME", "KIND", "LINE", "PARENT", "FILE_ID", "ID"):
        assert column not in selected, selected

    fetched = len(session.connection().exec_driver_sql(statement, params).fetchall())
    assert 0 < fetched < distinct_names


def test_freshness_is_three_valued_and_every_reader_carries_its_verdict(
    session, workspace, mapped_repo
):
    """AC9 / AC2.3-AC2.5. No partition, a sha mismatch and a genuine zero hit
    all render as `[]` otherwise — the collapse 'No silent failures' forbids,
    and the one 282's explicit NOT-FOUND cannot be built on."""
    assert map_freshness(session, workspace.id, mapped_repo) == Freshness.NO_PARTITION

    build_symbol_map(session, workspace.id, mapped_repo)
    assert map_freshness(session, workspace.id, mapped_repo) == Freshness.MATCHES

    genuinely_absent = definitions_for(session, workspace.id, mapped_repo, "no_such_symbol")
    assert genuinely_absent.rows == []
    assert genuinely_absent.freshness == Freshness.MATCHES

    _write(mapped_repo, "pkg/later.py", "def later():\n    return 1\n")
    _commit(mapped_repo, "feat: move HEAD past the build")

    assert map_freshness(session, workspace.id, mapped_repo) == Freshness.SHA_MISMATCH
    stale = definitions_for(session, workspace.id, mapped_repo, "render")
    assert stale.rows
    assert stale.freshness == Freshness.SHA_MISMATCH
    assert stale.freshness != genuinely_absent.freshness


@pytest.mark.parametrize(
    "reader",
    [
        lambda s, w, r: definitions_for(s, w, r, "render"),
        lambda s, w, r: outline_for(s, w, r, "pkg/widget.py"),
        lambda s, w, r: suggest_names(s, w, r, "rendr"),
    ],
    ids=["definitions_for", "outline_for", "suggest_names"],
)
def test_no_reader_returns_bare_rows(session, workspace, mapped_repo, reader):
    """AC9 / AC2.4. A caller must not be able to obtain rows without the
    verdict; a `map_freshness()` the caller is trusted to call first is a
    convention, not a contract."""
    build_symbol_map(session, workspace.id, mapped_repo)

    read = reader(session, workspace.id, mapped_repo)

    assert read.freshness in set(Freshness)
    assert isinstance(read.rows, list)  # py-org: allow-isinstance - shape of a return value


def test_a_build_against_a_linked_worktree_stores_the_worktrees_line_numbers(
    session, workspace, worktree_pair
):
    """AC9 / AC5.6, and R2's highest-ranked risk made falsifiable. The obvious
    signature `build_symbol_map(session, workspace)` would walk
    `Workspace.repo_path` while `identify()` derives from wherever the caller
    is, so a build invoked from a worktree writes rows stamped with the
    worktree's identity holding the primary checkout's line numbers. Every
    fixture that passes one root to both derivations passes either way; this
    one passes two."""
    primary, linked = worktree_pair
    build_symbol_map(session, workspace.id, primary)

    report = build_symbol_map(session, workspace.id, linked)

    assert report.checkout_identity == identify(linked) != identify(primary)
    assert report.head_sha == head_sha(linked) != head_sha(primary)

    primary_rows = {
        r.name: r.line
        for r in _symbols_in(
            session, _partition(session, workspace.id, primary).id, "pkg/widget.py"
        )
    }
    linked_rows = {
        r.name: r.line
        for r in _symbols_in(session, _partition(session, workspace.id, linked).id, "pkg/widget.py")
    }

    assert linked_rows["Widget"] == primary_rows["Widget"] + 2
    assert linked_rows == {name: line + 2 for name, line in primary_rows.items()}
    assert outline_for(session, workspace.id, linked, "pkg/widget.py").freshness == (
        Freshness.MATCHES
    )


def test_the_package_never_reads_the_workspaces_recorded_repo_path():
    """AC9 / AC5.7. One derivation, at the top of the request: a second one in
    a helper is where a correct-looking answer gets reported."""
    for module in _package_modules():
        assert "repo_path" not in module.read_text(encoding="utf-8"), module.name


def test_the_public_surface_is_exactly_five_functions():
    """R5: consumers (282, 283, 284, 300, 304, 385) import from here and
    nothing deeper, so the seam is worth pinning."""
    exported = {
        name
        for name in getattr(symbol_map_package, "__all__", [])
        if callable(getattr(symbol_map_package, name, None))
    }

    assert exported == {
        "build_symbol_map",
        "definitions_for",
        "outline_for",
        "suggest_names",
        "map_freshness",
    }


def test_a_build_writes_no_file_into_the_repository(session, workspace, mapped_repo):
    """AC2's last clause: the map lives in the database, and a file written
    into the tree gets swept into an unrelated ticket's commit."""
    before = _tree_files(mapped_repo)

    build_symbol_map(session, workspace.id, mapped_repo)

    assert _tree_files(mapped_repo) == before


# ==========================================================================
# R6 / AC6.1-AC6.5, AC10 — the partition-retirement invariant
# ==========================================================================


def _register_partition(session: Session, workspace_id: str, root: Path) -> SymbolMapPartition:
    row = SymbolMapPartition(
        workspace_id=workspace_id,
        checkout_identity=identify(root),
        checkout_root=str(Path(os.path.realpath(root))),
        head_sha="0" * 40,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_the_invariant_is_registered_expected_with_a_repair_and_a_reason():
    """AC10 / AC6.1. Verified `services/invariants.py:84-105`: `repair=None` is
    a permanent property, and a report-only invariant reports every violation
    on every pass forever. Over ~83 ephemeral checkouts that is a
    backlog-finding firehose, so 'report-only first run' is not a mode the
    registry has."""
    registered = [inv for inv in INVARIANTS if inv.name == "orphaned_symbol_map_partition"]

    assert len(registered) == 1
    invariant = registered[0]
    assert invariant.reentry == InvariantReentry.EXPECTED
    assert invariant.repair is not None
    assert invariant.expected_because
    assert invariant.ticket == "lg-code-knowledge-281"


def test_no_partitions_registered_finds_nothing_and_files_nothing(session, workspace):
    """AC10 / AC6.2. 'Nothing to judge' is the state 281 actually ships in:
    no production writer, so the live table is empty."""
    assert partitions_module.orphaned_partitions(session) == []


def test_partitions_registered_but_none_resolving_present_refuses_the_pass(
    session, workspace, tmp_path
):
    """AC10 / AC6.3. A detector that examines nothing and reports zero is the
    classic failure here; 'nothing to do' and 'I could not tell' must not be
    the same answer. Every root absent at once is what an unmounted volume or
    a wrong-host database looks like, and repairing on it deletes every map."""
    gone = _register_partition(session, workspace.id, tmp_path / "ghost-one")
    also_gone = _register_partition(session, workspace.id, tmp_path / "ghost-two")

    violations = partitions_module.orphaned_partitions(session)

    assert len(violations) == 1
    assert {gone.id, also_gone.id}.isdisjoint({v.subject_id for v in violations})
    assert "refus" in violations[0].detail.lower()

    assert partitions_module.retire_orphaned_partitions(session, violations) == 0
    assert len(session.exec(select(SymbolMapPartition)).all()) == 2


def test_only_the_absent_partition_is_retired_when_others_are_present(
    session, workspace, mapped_repo, tmp_path
):
    """AC10 / AC6.4. Symbol rows, then file rows, then the partition row last,
    one transaction per partition — enumerated from `symbol_map_partitions`
    and never from the rows being deleted."""
    build_symbol_map(session, workspace.id, mapped_repo)
    live = _partition(session, workspace.id, mapped_repo)
    live_symbols = len(_symbol_rows(session, live.id))
    assert live_symbols
    orphan = _register_partition(session, workspace.id, tmp_path / "removed-checkout")

    violations = partitions_module.orphaned_partitions(session)
    assert [v.subject_id for v in violations] == [orphan.id]

    assert partitions_module.retire_orphaned_partitions(session, violations) == 1

    assert [p.id for p in session.exec(select(SymbolMapPartition)).all()] == [live.id]
    assert len(_symbol_rows(session, live.id)) == live_symbols
    assert len(_file_rows(session, live.id)) == len(tracked_files(mapped_repo))


def test_an_orphans_file_and_symbol_rows_go_with_it(session, workspace, mapped_repo, tmp_path):
    build_symbol_map(session, workspace.id, mapped_repo)
    orphan = _partition(session, workspace.id, mapped_repo)
    orphan.checkout_root = str(tmp_path / "vanished")
    session.add(orphan)
    session.commit()

    violations = partitions_module.orphaned_partitions(session)
    partitions_module.retire_orphaned_partitions(session, violations)

    assert session.exec(select(SymbolMapPartition)).all() == []
    assert session.exec(select(SymbolMapFile)).all() == []
    assert session.exec(select(SymbolMapSymbol)).all() == []


def test_a_filesystem_that_will_not_answer_aborts_the_pass(session, workspace, mapped_repo):
    """AC10 / AC6.5. Verified `directory_release.py:143`: ABSENT means ENOENT
    or ENOTDIR only, and every other OSError is raised. Reading EACCES or EIO
    as 'absent' is one step short of deleting a live checkout's map."""
    build_symbol_map(session, workspace.id, mapped_repo)

    with mock.patch.object(
        partitions_module, "directory_state", side_effect=PermissionError("EACCES")
    ):
        violations = partitions_module.orphaned_partitions(session)

    assert len(violations) == 1
    assert "refus" in violations[0].detail.lower()
    assert partitions_module.retire_orphaned_partitions(session, violations) == 0
    assert len(session.exec(select(SymbolMapPartition)).all()) == 1


def test_liveness_is_decided_by_directory_state_and_not_by_a_weaker_probe():
    """`git worktree list` cannot see a plain checkout, and `Path.exists()`
    turns 'the kernel will not say' into 'there is nothing here'."""
    source = (PACKAGE_ROOT / "partitions.py").read_text(encoding="utf-8")

    assert "directory_state" in source
    assert "worktree list" not in source
    assert ".exists()" not in source


# ==========================================================================
# AC12 — structural assertions: one process seam, no trigger, no surface
# ==========================================================================


def test_only_sources_shells_git():
    """R3.1. Eleven-plus sites in `loregarden/` spell `rev-parse HEAD` their
    own way; inside this package there is one."""
    call_sites = {
        module.name: module.read_text(encoding="utf-8").count("run_git(")
        for module in _package_modules()
    }

    assert {name for name, count in call_sites.items() if count} == {"sources.py"}


def test_every_git_call_in_the_package_passes_an_explicit_cwd():
    """AC12 / AC3.6. Verified: `run_git` defaults `cwd=None`, i.e. the
    process's cwd — and both `GIT_DIR` and an ambient cwd override intent."""
    source = (PACKAGE_ROOT / "sources.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)  # py-org: allow-isinstance - ast node dispatch
        and getattr(node.func, "id", getattr(node.func, "attr", "")) == "run_git"
    ]

    assert calls, "sources.py is the module that shells git"
    for call in calls:
        cwd = next((kw for kw in call.keywords if kw.arg == "cwd"), None)
        assert cwd is not None, ast.get_source_segment(source, call)
        assert ast.get_source_segment(source, cwd.value) == "repo_root"


@pytest.mark.parametrize(
    "forbidden",
    [
        "subprocess.run",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "os.system",
        "os.popen",
        "os.execv",
        "os.spawnv",
        "importlib.import_module",
    ],
)
def test_no_module_reaches_a_process_by_another_spelling(forbidden):
    """AC12 / AC3.8. A single-module process seam is satisfiable while still
    spawning one by a name a static import walk cannot see."""
    for module in _package_modules():
        assert forbidden not in module.read_text(encoding="utf-8"), module.name


FORBIDDEN_IMPORTS = (
    "loregarden.mcp",
    "loregarden.api",
    "loregarden.cli",
    "loregarden.services.builtin_orchestrator",
    "loregarden.services.workflow_state",
    "loregarden.services.workflow_routing",
    "loregarden.services.orchestration",
)


@pytest.mark.parametrize("module", _package_modules(), ids=lambda p: p.name)
def test_no_module_in_the_package_can_reach_the_orchestrator(module):
    """A derived index must not be able to move a ticket."""
    for name in imported_names(module.read_text(encoding="utf-8")):
        for forbidden in FORBIDDEN_IMPORTS:
            assert not (name == forbidden or name.startswith(f"{forbidden}.")), (
                f"{module.name} imports {name}"
            )


TRIGGER_SURFACES = (
    Path(settings.repo_root) / "server" / "loregarden" / "services" / "orchestration.py",
    Path(settings.repo_root) / "server" / "loregarden" / "services" / "builtin_orchestrator.py",
    Path(settings.repo_root) / "server" / "loregarden" / "services" / "workflow_state.py",
    Path(settings.repo_root) / "server" / "loregarden" / "services" / "reconciliation.py",
    Path(settings.repo_root) / "server" / "loregarden" / "mcp",
    Path(settings.repo_root) / "server" / "loregarden" / "cli",
    Path(settings.repo_root) / "client" / "src",
    Path(settings.repo_root) / "agent_context" / "orchestration",
    Path(settings.repo_root) / "lefthook.yml",
)


@pytest.mark.parametrize("surface", TRIGGER_SURFACES, ids=lambda p: p.name)
def test_nothing_builds_or_schedules_the_map(surface):
    """AC12 / AC5.9, and the sentence the gate is owed: 281 ships a schema, an
    extractor, five helpers, an invariant and the tests that measure them.
    NOTHING BUILDS THE MAP IN PRODUCTION WHEN 281 LANDS — no MCP tool, no CLI
    noun, no git hook, no scheduler entry. Those are 282 and 284.

    `services/invariant_registry.py` is deliberately not in this list: the
    invariant entry is the one reference 281 is supposed to add.
    """
    if not surface.exists():
        pytest.skip(f"{surface} is not present in this checkout")

    sources = sorted(surface.rglob("*")) if surface.is_dir() else [surface]
    offenders = [
        path.name
        for path in sources
        if path.is_file() and "symbol_map" in path.read_text(encoding="utf-8", errors="ignore")
    ]

    assert offenders == []
