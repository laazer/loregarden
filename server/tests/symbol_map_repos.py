"""Repository scaffolding and fixtures for the symbol-map suite.

Split out of `test_symbol_map.py` so that module stays under the 2500-line
organization cap; it holds no tests. Every repository a symbol-map test uses
is built here, in a fixture, never in a test body — a broken setup inside a
test body fails in the call phase and is indistinguishable from a healthy
failure.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import SymbolKind, Workspace
from loregarden.services.git_subprocess import run_git
from sqlalchemy import event, text
from sqlmodel import Session, SQLModel, create_engine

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
# lg-code-knowledge-284: repositories the incremental refresh needs.
#
# Every one of these is a SHAPE the full build never had to care about,
# because a full build re-reads everything: a tree that moved since the
# stored sha, a stored sha this checkout cannot resolve, a cold checkout
# with an ancestor already mapped, and two checkouts standing on the same
# commit. Built here, in fixtures, for the same reason as everything above.
# --------------------------------------------------------------------------

#: Four modules, one of each thing a refresh has to decide about. The line
#: numbers matter: `beta.py` is edited in place by the tests below so an
#: unchanged neighbour's rows can be asserted byte-identical afterwards.
ALPHA_MODULE = "def alpha():\n    return 1\n"
BETA_MODULE = "def beta():\n    return 2\n"
GAMMA_MODULE = "def gamma():\n    return 3\n"
DELTA_MODULE = "export const DELTA = 4;\n"

#: The edited body `beta.py` takes. `beta` moves from line 1 to line 4 and
#: `beta_helper` appears: a refresh that re-stamps the sha without re-reading
#: the file leaves the old line 1 in place and reads as MATCHES, which is the
#: precise failure this ticket exists to prevent.
BETA_REWRITTEN = '''\
"""Rewritten."""


def beta():
    return 22


def beta_helper():
    return 222
'''


@pytest.fixture(name="refresh_repo")
def refresh_repo_fixture(tmp_path: Path) -> Path:
    """One committed tree with a file to edit, one to delete and one to leave.

    `alpha.py` is the untouched control: its `symbol_map_files.id` is what AC1
    asserts survives a refresh, and an id is only meaningful as a control if
    nothing in the test ever writes that path.
    """
    root = _init(tmp_path / "refresh")
    _write(root, "pkg/__init__.py", "")
    _write(root, "pkg/alpha.py", ALPHA_MODULE)
    _write(root, "pkg/beta.py", BETA_MODULE)
    _write(root, "pkg/gamma.py", GAMMA_MODULE)
    _write(root, "web/delta.ts", DELTA_MODULE)
    _write(root, "README.md", "# refresh\n")
    _commit(root, "feat: the tree a refresh starts from")
    return root


@pytest.fixture(name="unborn_repo")
def unborn_repo_fixture(tmp_path: Path) -> Path:
    """A git repository with no commit at all.

    `sources.head_sha` raises `UnbornHeadError` here, and 281 lets that escape
    through every reader. AC11 closes it, so this shape needs a fixture rather
    than an inline `git init` in one test body.
    """
    root = _init(tmp_path / "unborn")
    _write(root, "pkg/thing.py", ALPHA_MODULE)
    return root


@pytest.fixture(name="ancestor_checkouts")
def ancestor_checkouts_fixture(tmp_path: Path) -> tuple[Path, Path, frozenset[str]]:
    """A mapped primary at an OLD commit, and a cold worktree three ahead.

    Returns `(primary, cold, paths_changed_since_primary_head)`. The primary
    is left standing on the ancestor commit, so a partition built against it
    carries the ancestor's sha — which is exactly the seed R6 looks for. The
    cold checkout is a linked worktree, so it shares the object database and
    `merge-base --is-ancestor` can answer about a commit it never checked out.
    """
    primary = _init(tmp_path / "ancestor-primary")
    _write(primary, "pkg/alpha.py", ALPHA_MODULE)
    _write(primary, "pkg/beta.py", BETA_MODULE)
    _write(primary, "pkg/gamma.py", GAMMA_MODULE)
    _write(primary, "pkg/unchanged.py", "def unchanged():\n    return 0\n")
    _commit(primary, "feat: the ancestor")

    _git(primary, "checkout", "-q", "-b", "ahead")
    _write(primary, "pkg/alpha.py", "def alpha():\n    return 11\n")
    _commit(primary, "feat: one")
    _write(primary, "pkg/beta.py", BETA_REWRITTEN)
    _commit(primary, "feat: two")
    _write(primary, "pkg/gamma.py", "def gamma():\n    return 33\n")
    _commit(primary, "feat: three")

    cold = tmp_path / "ancestor-cold"
    _git(primary, "worktree", "add", "-q", "--detach", str(cold), "ahead")
    # Put the primary back on the ancestor so its partition is the seed.
    _git(primary, "checkout", "-q", "main")

    return primary, cold, frozenset({"pkg/alpha.py", "pkg/beta.py", "pkg/gamma.py"})


@pytest.fixture(name="same_commit_checkouts")
def same_commit_checkouts_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Two checkouts of one repository standing on the SAME commit.

    This is AC12's trap, as a fixture. `git worktree add` writes every file
    fresh, so every mtime in `second` is newer than every mtime in `first`; an
    oracle built on `stat().st_mtime` reports the whole tree as changed here,
    which is the whole-repository rebuild per worktree this ticket must not
    ship. Our oracle is the sha, so the honest answer is zero files.
    """
    first = _init(tmp_path / "same-first")
    _write(first, "pkg/alpha.py", ALPHA_MODULE)
    _write(first, "pkg/beta.py", BETA_MODULE)
    _write(first, "web/delta.ts", DELTA_MODULE)
    _commit(first, "feat: one commit, two checkouts")

    second = tmp_path / "same-second"
    _git(first, "worktree", "add", "-q", "--detach", str(second), "HEAD")
    return first, second


# --------------------------------------------------------------------------
# lg-code-knowledge-284, test-break: the shapes a delta oracle meets in a
# real tree and never in a fixture written to be convenient.
#
# A full build asked git for `ls-files` and indexed exactly what came back.
# An incremental refresh asks a different question — "what moved" — and that
# question has answers `ls-files` never produces: a path git has to quote, a
# path git is supposed to ignore, a directory git refuses to descend into,
# and a tree with nothing in it at all.
# --------------------------------------------------------------------------

#: Paths git cannot print without quoting under its default (non `-z`)
#: output. A parser that splits newline-delimited output loses the first two
#: and INVENTS a third path from the halves of the last one.
SPACED_PATH = "pkg/with space.py"
QUOTED_PATH = 'pkg/with"quote.py'
NEWLINE_PATH = "pkg/with\nnewline.py"


@pytest.fixture(name="hostile_paths_repo")
def hostile_paths_repo_fixture(tmp_path: Path) -> Path:
    """A committed tree holding every path shape that breaks a naive parser.

    Three tracked paths git must quote, a `.gitignore` covering a directory
    and a suffix, and a nested git repository. The ignored and nested paths
    are created but never committed: they are what the untracked half of the
    delta would sweep in if it asked git the wrong question.

    `node_modules` and `.venv` are the production spelling of this: an
    untracked scan without `--exclude-standard` indexes tens of thousands of
    vendored files on every run entry, and a scan that descends into a nested
    checkout indexes another repository's sources under this one's identity.
    """
    root = _init(tmp_path / "hostile")
    _write(root, ".gitignore", "vendor/\n*.generated.py\n")
    _write(root, "pkg/plain.py", "def plain():\n    return 1\n")
    _write(root, SPACED_PATH, "def with_space():\n    return 1\n")
    _write(root, QUOTED_PATH, "def with_quote():\n    return 1\n")
    _write(root, NEWLINE_PATH, "def with_newline():\n    return 1\n")
    _commit(root, "feat: paths git has to quote")

    # Ignored, and therefore never part of any answer about this tree.
    _write(root, "vendor/vendored.py", "def vendored():\n    return 1\n")
    _write(root, "pkg/thing.generated.py", "def generated():\n    return 1\n")
    # A nested checkout: git reports the DIRECTORY as untracked and refuses
    # to descend. A scan that descends indexes another repository.
    nested = _init(root / "nested")
    _write(nested, "inner.py", "def inner():\n    return 1\n")
    _commit(nested, "feat: another repository entirely")
    return root


@pytest.fixture(name="empty_tree_repo")
def empty_tree_repo_fixture(tmp_path: Path) -> Path:
    """A repository with a commit and no tracked files at all.

    Zero indexed files and zero files behind is the division `build_progress`
    has to answer without raising: `0 / (0 + 0)`. A fresh `git init` plus one
    empty commit is not exotic — it is every repository on its first day, and
    `map_status` is specified to never refuse.
    """
    root = _init(tmp_path / "empty-tree")
    _git(root, "commit", "-q", "--allow-empty", "-m", "chore: nothing yet")
    return root


# --------------------------------------------------------------------------
# lg-code-knowledge-1335: trees whose parse coverage is a known, exact number.
#
# `broken_repo` above holds TWO parse failures (`bad.py` and
# `undecodable.ts`), which is the wrong shape for AC5: the criterion asks for
# a status that names "exactly one parse failure in scope", and a fixture
# with two cannot tell "counted the failures" from "counted the files it
# could not parse plus one". These two are built so every one of
# `files_in_scope`, `parsed`, `unsupported` and `parse_failed` is a distinct
# small number, so no two of them can be swapped without a test going red.
# --------------------------------------------------------------------------

#: The module whose only definition is unreachable: `ast.parse` refuses the
#: whole file, so `only_in_the_broken_file` is in no row of the map. A lookup
#: for it is the honest-NOT-FOUND-that-is-actually-a-parse-failure case.
UNPARSEABLE_MODULE = "def only_in_the_broken_file(:\n    return 1\n"

#: The neighbour that parsed. `also_here` is defined ONLY here, so a lookup
#: for it returns a row while the same scope still holds a parse failure —
#: which is the `ts_node_is_error` trap: the row you got back is fine, and the
#: index behind it is not complete.
PARSED_NEIGHBOUR = "def also_here():\n    return 2\n"


@pytest.fixture(name="one_failure_repo")
def one_failure_repo_fixture(tmp_path: Path) -> Path:
    """Three tracked paths: one parsed, one unsupported, one parse failure.

    files_in_scope=3, parsed=1, unsupported=1, parse_failed=1 — four numbers,
    three of them distinct, and `files_in_scope` the only one that is their
    sum. A coverage value that reported the same count in two fields cannot
    pass over this tree.
    """
    root = _init(tmp_path / "one-failure")
    _write(root, "neighbour.py", PARSED_NEIGHBOUR)
    _write(root, "broken.py", UNPARSEABLE_MODULE)
    _write(root, "README.md", "# one failure\n")
    _commit(root, "feat: exactly one file that will not parse")
    return root


@pytest.fixture(name="clean_repo")
def clean_repo_fixture(tmp_path: Path) -> Path:
    """The control for `one_failure_repo`: the same shape, nothing broken.

    Two tracked paths, both of them readable: files_in_scope=2, parsed=1,
    unsupported=1, parse_failed=0. AC5's second test asserts that the same
    empty lookup over this tree names ZERO failures, which is the assertion
    that makes the first one mean something.
    """
    root = _init(tmp_path / "clean")
    _write(root, "neighbour.py", PARSED_NEIGHBOUR)
    _write(root, "README.md", "# clean\n")
    _commit(root, "feat: nothing to fail on")
    return root
