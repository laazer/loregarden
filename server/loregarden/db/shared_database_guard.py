"""Keep an unmerged branch from migrating the shared database.

Every entry point migrates the database it opens — the server at boot, and the
CLI on every `mcp call`. The CLI, run from a linked worktree, opens the
*primary* checkout's database, so a branch that adds a migration applies it to
the live database the first time an agent on that branch reaches for the CLI.
That is how `0138_runtime_exit_actions` landed on 2026-09-16, during its own
ticket's implement run: live then carried an id main did not know, and
`refuse_stale_write` turned every write from a main build away for two weeks,
until agents learned to pass `--allow-stale` past it.

The rule: from a linked worktree, a migration may be applied to the primary
checkout's database only once `origin/main` ships it. The primary checkout
itself, sandboxes, test databases and anything main already has are untouched;
so is anything inside the worktree, which can itself sit inside the primary.
A ledger this cannot read refuses too — guessing "shipped" is the failure this
exists to stop.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

from loregarden.db.migration_registry import ids_declared_in_source
from loregarden.db.migrations_runner import pending_migration_ids
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.git_trees import main_working_tree
from sqlalchemy import Engine, inspect

#: The checkout this build's code sits in — `server/loregarden/db/` is three levels
#: below it. The one derivation of that question: `db/migrations` and `cli/mcp_tools`
#: import this rather than re-deriving it, because two answers to "which checkout am
#: I?" drift apart silently, and both the migration guard and the primary-checkout
#: write guard are built on top of the answer.
CODE_ROOT = Path(__file__).resolve().parents[3]

#: The ref whose ledger decides what has shipped.
SHIPPED_REF = "origin/main"
_LEDGER_PATH = "server/loregarden/db/migration_ids.py"
_LEDGER_NAME = "SHIPPED_MIGRATION_IDS"
_VERSIONS_DIR = "server/loregarden/db/versions"


class UnshippedMigrationError(RuntimeError):
    """A worktree build tried to migrate the shared database ahead of main."""


def _git_stdout(cwd: Path, *args: str) -> str:
    result = run_git(list(args), cwd=cwd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise UnshippedMigrationError(
            f"cannot tell which migrations {SHIPPED_REF} ships: "
            f"`git {' '.join(args)}` failed in {cwd}: {result.stderr.strip()}"
        )
    return result.stdout


def primary_checkout(code_root: Path) -> Path:
    """The checkout whose `.git` directory `code_root` shares.

    One answer, one place: `git_trees.main_working_tree` is the same question,
    and a second derivation of it is what let `ensure_ticket_branch` drift
    (lg-milestone-that-916). This keeps the guard's contract — a Path or a
    raise, never None — because a topology that cannot be read must refuse
    rather than guess what has shipped.
    """
    primary = main_working_tree(code_root)
    if primary is None:
        raise UnshippedMigrationError(
            f"cannot tell which checkout {code_root} shares a repository with, so "
            "migrating the database it opens cannot be shown to be safe."
        )
    return primary


def _frozen_ledger_ids(code_root: Path, ref: str) -> frozenset[str]:
    source = _git_stdout(code_root, "show", f"{ref}:{_LEDGER_PATH}")
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.AnnAssign)  # py-org: allow-isinstance - ast node walking
            and isinstance(node.target, ast.Name)  # py-org: allow-isinstance - ast node walking
            and node.target.id == _LEDGER_NAME
            and node.value is not None
        ):
            return frozenset(ast.literal_eval(node.value))
    raise UnshippedMigrationError(f"{ref}:{_LEDGER_PATH} defines no {_LEDGER_NAME}")


def _versioned_ids(code_root: Path, ref: str) -> frozenset[str]:
    """Ids the `db/versions/` modules at ``ref`` declare.

    An empty listing is a real answer — a main that predates the package, or
    has no versioned migration yet — and git exits 0 for it.
    """
    listing = _git_stdout(
        code_root, "ls-tree", "--full-tree", "--name-only", ref, f"{_VERSIONS_DIR}/"
    )
    ids: set[str] = set()
    for path in listing.splitlines():
        if path.endswith(".py"):
            ids.update(ids_declared_in_source(_git_stdout(code_root, "show", f"{ref}:{path}")))
    return frozenset(ids)


def shipped_migration_ids(code_root: Path, ref: str = SHIPPED_REF) -> frozenset[str]:
    """Every migration id ``ref`` ships, read without checking anything out."""
    return _frozen_ledger_ids(code_root, ref) | _versioned_ids(code_root, ref)


def _shared_from_worktree(database: Path, code_root: Path) -> bool:
    """Whether ``database`` is the primary checkout's, opened by a linked worktree's build."""
    primary = primary_checkout(code_root)
    worktree = code_root.resolve()
    if primary == worktree:
        return False
    target = database.resolve()
    # Claude Code nests worktrees inside the primary (`.claude/worktrees/<name>`),
    # so a path under the primary is not enough to call it live: the worktree's
    # own files, such as the `task sandbox` copy in its data/, are the branch's.
    return target.is_relative_to(primary) and not target.is_relative_to(worktree)


def assert_may_create_tables(database: Path | None, missing: list[str], *, code_root: Path) -> None:
    """Raise if ``create_all`` here would add tables to live data from a worktree build.

    `init_db` runs `create_all` before any migration, so without this a branch
    that adds a model created its table in the live database before
    `assert_may_migrate` was ever asked; and a branch that adds a model with no
    migration was never asked at all. Unlike migration ids, which tables main
    ships cannot be read from its source reliably, so any table refuses: main's
    own server creates every table main models when it starts.
    """
    if not missing or database is None or not _shared_from_worktree(database, code_root):
        return
    raise UnshippedMigrationError(
        f"Refusing to create {', '.join(sorted(missing))} in the shared database {database}: "
        f"this build runs from the worktree {code_root}, and only main's server creates "
        "tables there. If main ships them, restart main's server (`./scripts/reload-backend.sh` "
        "from the primary checkout); otherwise use the MCP tools, run the CLI from a checkout "
        "of main, or test against a copy (`task sandbox`)."
    )


def assert_may_migrate(database: Path | None, pending: list[str], *, code_root: Path) -> None:
    """Raise if applying ``pending`` here would migrate live data ahead of main."""
    if not pending or database is None or not _shared_from_worktree(database, code_root):
        return
    unshipped = [mid for mid in pending if mid not in shipped_migration_ids(code_root)]
    if not unshipped:
        return
    raise UnshippedMigrationError(
        f"Refusing to apply {', '.join(unshipped)} to the shared database {database}: "
        f"this build runs from the worktree {code_root}, and {SHIPPED_REF} does not ship "
        "them yet. Applied now, live would carry ids main cannot read, and every write "
        "from a main build would be refused until this branch merges. Use the MCP tools "
        "(served by main's server), run the CLI from a checkout of main, or test against "
        "a copy (`task sandbox`). If it has merged, `git fetch origin` and retry."
    )


def assert_may_change_shared_schema(
    engine: Engine, tables: Iterable[str], registered: list[str], *, code_root: Path
) -> None:
    """Refuse before anything is written: both `create_all` and the migrations.

    `init_db` calls this first. Guarding only `apply_migrations` left
    `create_all`, which runs before it, free to add a branch's new tables to the
    shared database from a worktree.
    """
    database = Path(engine.url.database) if engine.url.database else None
    if database is None:
        return
    present: set[str] = set()
    # No file is a database with no tables; connecting would create it.
    if database.is_file():
        with engine.connect() as conn:
            present = set(inspect(conn).get_table_names())
    assert_may_create_tables(
        database, [table for table in tables if table not in present], code_root=code_root
    )
    assert_may_migrate(database, pending_migration_ids(engine, registered), code_root=code_root)
