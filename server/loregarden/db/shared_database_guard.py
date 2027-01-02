"""Keep an unmerged branch from migrating the shared database.

Every entry point migrates the database it opens — the server at boot, and the
CLI on every `mcp call`. The CLI, run from a linked worktree, opens the
*primary* checkout's database, so a branch that adds a migration applies it to
the live database the first time an agent on that branch reaches for the CLI.
That is how `0138_runtime_exit_actions` landed on 2026-09-16, during its own
ticket's implement run: live then carried an id main did not know, and
`refuse_stale_write` turned every write from a main build away for two weeks,
until agents learned to pass `--allow-stale` past it.

The rule has two arms, because "which kind of checkout am I?" has two answers
that can both reach live data.

Arm W: from a linked worktree, a migration may be applied to the primary
checkout's database only once `origin/main` ships it. Sandboxes, test databases
and anything main already has are untouched; so is anything inside the worktree,
which can itself sit inside the primary.

Arm P: the primary checkout used to be exempt by construction — `primary ==
worktree -> return False` — and it is the one checkout that both boots the live
server and gets parked on ticket branches, by `ensure_ticket_branch`, by the
worktree-off fallbacks and by the editor. So when the primary checkout is not
readably on `main`, an unshipped migration is refused against the live database
too (lg-carry-product-824). Arm P is identity, never containment: only the one
file `config.DEFAULT_DATABASE_URL` names, so `data/cli-main-build` and every
`task sandbox` copy under `data/` stay the branch's to migrate. It covers
migrations only — `assert_may_create_tables` keeps the arm-W-only predicate,
because a table main does not model is never read by a main build, while an
unshipped migration *id* turns every write from every main build away.

A ledger this cannot read refuses too — guessing "shipped" is the failure this
exists to stop, and so is guessing which branch the checkout is on.
"""

from __future__ import annotations

import ast
import logging
from collections.abc import Iterable, Sequence
from pathlib import Path

from loregarden.config import DEFAULT_DATABASE_URL
from loregarden.db.migration_registry import ids_declared_in_source
from loregarden.db.migrations_runner import pending_migration_ids
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.git_trees import main_working_tree
from loregarden.services.path_resolve import collides, resolve_sqlite_path
from loregarden.services.worktree_snapshot import read_tree
from sqlalchemy import Engine, inspect

logger = logging.getLogger(__name__)

#: The checkout this build's code sits in — `server/loregarden/db/` is three levels
#: below it. The one derivation of that question: `db/migrations` and `cli/mcp_tools`
#: import this rather than re-deriving it, because two answers to "which checkout am
#: I?" drift apart silently, and both the migration guard and the primary-checkout
#: write guard are built on top of the answer.
CODE_ROOT = Path(__file__).resolve().parents[3]

#: The ref whose ledger decides what has shipped.
SHIPPED_REF = "origin/main"
#: The branch that ref tracks, derived rather than spelled a second time: two
#: spellings of "main" agree until one of them changes, after which the primary
#: checkout's exemption silently answers the wrong question.
MAIN_BRANCH = SHIPPED_REF.removeprefix("origin/")
#: How many unshipped ids a refusal names before it counts the rest. `db init`
#: asks with every registered id pending, and a 138-id wall is not a log line.
_IDS_NAMED = 3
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
    paths = [path for path in listing.splitlines() if path.endswith(".py")]
    ids: set[str] = set()
    for source in _blobs_at(code_root, ref, paths):
        ids.update(ids_declared_in_source(source))
    return frozenset(ids)


def _blobs_at(code_root: Path, ref: str, paths: Sequence[str]) -> list[str]:
    """The text of every ``ref:path``, read in one `git cat-file --batch`.

    One `git show` per file spawned ~190 subprocesses for the versions package
    and took 4 s, which put the test that reads this over the per-test ceiling.
    """
    if not paths:
        return []
    result = run_git(
        ["cat-file", "--batch"],
        cwd=code_root,
        check=False,
        capture_output=True,
        input="".join(f"{ref}:{path}\n" for path in paths).encode(),
    )
    if result.returncode != 0:
        raise UnshippedMigrationError(
            f"cannot tell which migrations {SHIPPED_REF} ships: "
            f"`git cat-file --batch` failed in {code_root}: {result.stderr.decode().strip()}"
        )
    return _split_batch(result.stdout, len(paths), ref, code_root)


def _split_batch(stdout: bytes, expected: int, ref: str, code_root: Path) -> list[str]:
    """Cut `cat-file --batch`'s `<sha> <type> <size>\n<contents>\n` records apart."""
    blobs: list[str] = []
    offset = 0
    while offset < len(stdout) and len(blobs) < expected:
        end = stdout.index(b"\n", offset)
        header = stdout[offset:end].split(b" ")
        if len(header) != 3:
            raise UnshippedMigrationError(
                f"cannot tell which migrations {SHIPPED_REF} ships: `git cat-file --batch` "
                f"in {code_root} answered {stdout[offset:end].decode(errors='replace')!r} for {ref}"
            )
        size = int(header[2])
        blobs.append(stdout[end + 1 : end + 1 + size].decode())
        offset = end + 1 + size + 1  # the newline git writes after each blob
    if len(blobs) != expected:
        raise UnshippedMigrationError(
            f"cannot tell which migrations {SHIPPED_REF} ships: `git cat-file --batch` in "
            f"{code_root} answered for {len(blobs)} of {expected} paths at {ref}"
        )
    return blobs


def shipped_migration_ids(code_root: Path, ref: str = SHIPPED_REF) -> frozenset[str]:
    """Every migration id ``ref`` ships, read without checking anything out."""
    return _frozen_ledger_ids(code_root, ref) | _versioned_ids(code_root, ref)


def _shared_from_worktree(database: Path, code_root: Path) -> bool:
    """Whether ``database`` is the primary checkout's, opened by a linked worktree's build."""
    return _is_the_primarys_data(database, primary_checkout(code_root), code_root.resolve())


def _is_the_primarys_data(database: Path, primary: Path, worktree: Path) -> bool:
    """Arm W's containment test, with the topology already read.

    Taken out of `_shared_from_worktree` so `assert_may_migrate` can ask both
    arms without resolving the primary checkout twice; the question and its
    answer are unchanged.
    """
    if primary == worktree:
        return False
    target = database.resolve()
    # Claude Code nests worktrees inside the primary (`.claude/worktrees/<name>`),
    # so a path under the primary is not enough to call it live: the worktree's
    # own files, such as the `task sandbox` copy in its data/, are the branch's.
    return target.is_relative_to(primary) and not target.is_relative_to(worktree)


def _parked_primary(database: Path, primary: Path, worktree: Path) -> tuple[str, str] | None:
    """Arm P: `(branch label, message clause)`, or None when the arm does not fire.

    The order is load-bearing, cheapest and non-raising first, and nothing here
    reads the ledger — the caller does that afterwards, so a primary checkout on
    `main` performs no `origin/main:` blob read at all:

    1. this build IS the primary checkout (a resolved-path equality);
    2. the target IS the live control-plane database — IDENTITY, through
       `path_resolve.collides`, exactly as `cli.mcp_tools
       .refuse_primary_checkout_write` asks it and for the reasons its docstring
       gives: APFS folds case where `Path.resolve()` does not, a hardlink needs
       no help from the filesystem, and a file with no inode yet must still be
       refusable. Containment would catch `<primary>/data/cli-main-build` — the
       remedy a sibling refusal names — and every `task sandbox` copy;
    3. the branch, from one `git status` (`worktree_snapshot.read_tree`). Not
       `git_boundary.current_branch`, which costs a `rev-parse` of its own.

    The three readings of HEAD get one template with one swapped clause, because
    three separately written messages drift and the drift is invisible until an
    operator reads the one nobody updated.
    """
    if primary != worktree:
        return None
    if collides(resolve_sqlite_path(DEFAULT_DATABASE_URL, primary), database) is None:
        return None
    tree = read_tree(primary)
    if not tree.readable:
        return (
            "a branch git could not name",
            f"could not be asked which branch it is on ({tree.unreadable_reason})",
        )
    if tree.branch == MAIN_BRANCH:
        return None
    if not tree.branch:
        return ("a detached HEAD (no branch)", "has a detached HEAD (no branch)")
    return (tree.branch, f"is on branch {tree.branch}")


def unshipped_migration_ids(pending: Iterable[str], code_root: Path) -> list[str]:
    """Those of ``pending`` that `origin/main` does not ship, in the order given.

    The slow step: one `git show` per versioned migration on `origin/main`. Both
    arms and the doctor check read it through here, so there is one answer to
    "which of these has shipped?".
    """
    shipped = shipped_migration_ids(code_root)
    return [mid for mid in pending if mid not in shipped]


def name_unshipped_ids(unshipped: list[str]) -> str:
    """At most `_IDS_NAMED` ids, then `and N more (<total> total)`.

    The total is the total UNSHIPPED, never the total pending: `loregarden db
    init` asks with every registered id pending, and naming 287 of them in a
    refusal about two migrations misleads about what is wrong.
    """
    if len(unshipped) <= _IDS_NAMED:
        return ", ".join(unshipped)
    rest = len(unshipped) - _IDS_NAMED
    return f"{', '.join(unshipped[:_IDS_NAMED])} and {rest} more ({len(unshipped)} total)"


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
    """Raise if applying ``pending`` here would migrate live data ahead of main.

    Nothing with nothing to apply pays for any of this, which is why the two
    cheap arguments are checked before the repository is even located.
    """
    if not pending or database is None:
        return
    primary = primary_checkout(code_root)
    worktree = code_root.resolve()
    if _is_the_primarys_data(database, primary, worktree):
        _refuse_from_a_worktree(database, pending, code_root)
        return
    parked = _parked_primary(database, primary, worktree)
    if parked is None:
        return
    branch, clause = parked
    # Before the ledger read, never after: that read is one `git show` per
    # versioned migration on origin/main, and seconds of silence in server boot
    # reads as a hang.
    logger.warning(
        "Primary checkout %s is on %s, not %s — checking whether its migrations are "
        "shipped before touching %s.",
        primary,
        branch,
        MAIN_BRANCH,
        database,
    )
    unshipped = unshipped_migration_ids(pending, code_root)
    if not unshipped:
        return
    raise UnshippedMigrationError(
        f"Refusing to apply {name_unshipped_ids(unshipped)} to the shared database "
        f"{database}: the primary checkout {primary} {clause}, and {SHIPPED_REF} does not "
        "ship them yet. Applied now, live would carry ids main cannot read, and every "
        "write from a main build would be refused until this branch merges. Put the "
        f"primary checkout back on {MAIN_BRANCH} "
        f"(`git -C {primary} checkout {MAIN_BRANCH}`), or test against a copy "
        "(`task sandbox`). If it has merged, `git fetch origin` and retry."
    )


def _refuse_from_a_worktree(database: Path, pending: list[str], code_root: Path) -> None:
    """Arm W's refusal, exactly as #438 shipped it — its wording is pinned by tests."""
    unshipped = unshipped_migration_ids(pending, code_root)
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
