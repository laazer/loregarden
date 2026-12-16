"""A worktree build may not migrate the shared database ahead of main.

`0138_runtime_exit_actions` reached the live database from its own ticket's
worktree two weeks before it merged; every write from a main build was refused
in between. These build a real primary checkout with a linked worktree and an
`origin/main` whose ledger ships one id, and ask the guard about each case.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest
from loregarden.cli import capacity as capacity_cli
from loregarden.cli import mcp_server, mcp_tools
from loregarden.cli import merge_queue as merge_queue_cli
from loregarden.cli.errors import EXIT_USAGE
from loregarden.cli.main import build_parser
from loregarden.cli.main import main as cli_main
from loregarden.config import DEFAULT_DATABASE_URL
from loregarden.db import migrations, shared_database_guard
from loregarden.db import session as db_session
from loregarden.db.shared_database_guard import (
    UnshippedMigrationError,
    assert_may_create_tables,
    assert_may_migrate,
    primary_checkout,
)
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import MergeQueueEntry, MergeQueueState
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.merge_queue_wait import HealthProbe, ServerHealth
from loregarden.services.path_resolve import resolve_sqlite_path
from sqlalchemy import Engine, inspect
from sqlmodel import Session, SQLModel, create_engine
from tests.db_templates import copy_database
from tests.factories import make_workspace

SHIPPED = "0001_shipped"
UNSHIPPED = "0002_branch_only"
SHIPPED_VERSIONED = "20261001_merged_already"
UNSHIPPED_VERSIONED = "20261002_branch_only"


def _git(cwd: Path, *args: str) -> None:
    run_git(
        ["-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def checkouts(tmp_path: Path) -> tuple[Path, Path]:
    """(primary, worktree): origin/main ships SHIPPED; live data sits in primary."""
    primary = tmp_path / "primary"
    ledger = primary / "server/loregarden/db/migration_ids.py"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(f'SHIPPED_MIGRATION_IDS: tuple[str, ...] = (\n    "{SHIPPED}",\n)\n')
    (ledger.parent / "versions").mkdir()
    (ledger.parent / "versions/merged_already.py").write_text(
        "from loregarden.db.versions import migration\n\n\n"
        f'@migration("{SHIPPED_VERSIONED}", after="{SHIPPED}")\n'
        "def m_merged_already(conn):\n    pass\n"
    )
    _git(tmp_path, "init", "-q", "-b", "main", str(primary))
    _git(primary, "add", ".")
    _git(primary, "commit", "-q", "-m", "ledger")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")
    (primary / "data").mkdir()
    (primary / "data/loregarden.db").touch()
    worktree = tmp_path / "worktree"
    _git(primary, "worktree", "add", "-q", "-b", "ticket", str(worktree))
    return primary.resolve(), worktree.resolve()


def test_the_fixture_is_what_the_guard_reads(checkouts):
    primary, worktree = checkouts
    assert primary_checkout(worktree) == primary
    assert primary_checkout(primary) == primary


def test_a_worktree_may_not_apply_an_unshipped_migration_to_live(checkouts):
    primary, worktree = checkouts

    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED) as refused:
        assert_may_migrate(primary / "data/loregarden.db", [SHIPPED, UNSHIPPED], code_root=worktree)

    assert SHIPPED not in str(refused.value).split("Refusing to apply ")[1].split(" to ")[0]


def test_a_worktree_may_apply_what_main_ships(checkouts):
    primary, worktree = checkouts
    assert_may_migrate(primary / "data/loregarden.db", [SHIPPED], code_root=worktree)


def test_a_versioned_migration_on_main_counts_as_shipped(checkouts):
    """`db/versions/` ids are read from main's source, not from the closed ledger."""
    primary, worktree = checkouts
    assert_may_migrate(primary / "data/loregarden.db", [SHIPPED_VERSIONED], code_root=worktree)


def test_a_worktree_may_not_apply_an_unshipped_versioned_migration_to_live(checkouts):
    primary, worktree = checkouts

    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED_VERSIONED):
        assert_may_migrate(
            primary / "data/loregarden.db",
            [SHIPPED_VERSIONED, UNSHIPPED_VERSIONED],
            code_root=worktree,
        )


def test_the_primary_checkout_migrates_its_own_database(checkouts):
    primary, _ = checkouts
    assert_may_migrate(primary / "data/loregarden.db", [UNSHIPPED], code_root=primary)


def test_a_worktree_migrates_a_database_outside_the_primary_freely(checkouts, tmp_path):
    """Sandboxes, snapshots and test databases are the branch's to migrate."""
    _, worktree = checkouts
    assert_may_migrate(tmp_path / "copy/loregarden.db", [UNSHIPPED], code_root=worktree)
    assert_may_migrate(worktree / "data/sandbox/loregarden.db", [UNSHIPPED], code_root=worktree)


def test_an_unreadable_ledger_refuses_rather_than_guessing(checkouts):
    primary, worktree = checkouts
    _git(primary, "update-ref", "-d", "refs/remotes/origin/main")

    with pytest.raises(UnshippedMigrationError, match="cannot tell"):
        assert_may_migrate(primary / "data/loregarden.db", [SHIPPED], code_root=worktree)


def test_apply_migrations_consults_the_guard_before_migrating(tmp_path):
    """The seam: the registry's entry point is where every boot and CLI call lands."""
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    SQLModel.metadata.create_all(engine)
    refusal = UnshippedMigrationError("refused")

    with mock.patch.object(migrations, "assert_may_migrate", side_effect=refusal) as guard:
        with pytest.raises(UnshippedMigrationError):
            migrations.apply_migrations(engine)

    database, pending = guard.call_args.args
    assert database == tmp_path / "fresh.db"
    assert pending == [mid for mid, _ in migrations.MIGRATIONS]
    # Refused before anything was written: not even the ledger exists.
    assert "schema_migrations" not in _tables(engine)


@pytest.fixture
def nested_worktree(checkouts) -> Path:
    """A worktree where Claude Code puts them: inside the primary checkout."""
    primary, _ = checkouts
    worktree = primary / ".claude/worktrees/ticket-nested"
    _git(primary, "worktree", "add", "-q", "-b", "nested", str(worktree))
    return worktree.resolve()


def test_a_nested_worktree_migrates_its_own_sandbox_copy(nested_worktree):
    """`task sandbox` copies live into the worktree's own data/; that copy is the branch's."""
    assert_may_migrate(
        nested_worktree / "data/sandbox/loregarden.db", [UNSHIPPED], code_root=nested_worktree
    )


def test_a_nested_worktree_still_may_not_migrate_live(checkouts, nested_worktree):
    primary, _ = checkouts

    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        assert_may_migrate(primary / "data/loregarden.db", [UNSHIPPED], code_root=nested_worktree)


def test_a_nested_worktree_may_not_migrate_another_worktrees_database(checkouts, nested_worktree):
    """Not live, but not this branch's either; the guard does not guess on someone else's data."""
    primary, worktree = checkouts
    sibling = primary / ".claude/worktrees/other/data/loregarden.db"

    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        assert_may_migrate(sibling, [UNSHIPPED], code_root=nested_worktree)


# --- test-break: the guard's contract, after S-8 makes it a wrapper ---------
#
# `primary_checkout` raises; `git_trees.main_working_tree` returns None. A
# wrapper that forgets the None is a `Path(None)` TypeError at a caller whose
# only handler is for `UnshippedMigrationError`, and the guard's whole purpose
# is that a topology it cannot read refuses rather than guesses.


def test_a_directory_with_no_repository_refuses_rather_than_guessing(tmp_path):
    outside = tmp_path / "not-a-repo"
    outside.mkdir()

    with pytest.raises(UnshippedMigrationError):
        primary_checkout(outside)


def test_a_directory_that_is_gone_refuses_the_same_way(tmp_path):
    """The half of "could not look" that escapes as an OSError today, because
    `run_git` passes `cwd` to `subprocess.run` and git never starts.
    `git_reading` classifies it; the wrapper has to keep classifying it.
    """
    with pytest.raises(UnshippedMigrationError):
        primary_checkout(tmp_path / "vanished")


def test_the_guard_module_still_imports_on_its_own():
    """S-8's stated escape hatch, as a check rather than a hope: the dedup is
    only allowed if `db` importing *up* into `services` does not cycle.
    """
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", "import loregarden.db.shared_database_guard"],
        check=True,
        capture_output=True,
        text=True,
    )


# --- reads migrate nothing --------------------------------------------------
#
# `merge-queue wait` is what CLAUDE.md says to run right after enqueueing a PR,
# and a branch with a new migration is a normal thing to enqueue. It used to
# open the database through `init_db`, which migrates, so from that worktree
# the guard refused a command that had nothing to write.


def _live_at_main(primary: Path, schema_template: Path) -> Engine:
    """The primary's live database: every table, every migration this build knows applied."""
    database = primary / "data/loregarden.db"
    database.unlink()
    copy_database(schema_template, database)
    engine = create_engine(f"sqlite:///{database}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE schema_migrations "
            "(id TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
        )
        for mid, _ in migrations.MIGRATIONS:
            conn.exec_driver_sql("INSERT INTO schema_migrations (id) VALUES (?)", (mid,))
    return engine


@pytest.fixture
def live_from_worktree(checkouts, schema_template) -> Iterator[Engine]:
    """Live data in the primary, migrated to main; a worktree build that also carries UNSHIPPED."""
    primary, worktree = checkouts
    engine = _live_at_main(primary, schema_template)
    branch = [*migrations.MIGRATIONS, (UNSHIPPED, lambda conn: None)]
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(migrations, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(db_session, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(migrations, "CODE_ROOT", worktree))
        stack.enter_context(mock.patch.object(db_session, "engine", engine))
        yield engine
    engine.dispose()


def _applied(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        return {row[0] for row in conn.exec_driver_sql("SELECT id FROM schema_migrations")}


def _merged_entry(engine: Engine) -> str:
    with Session(engine) as session:
        workspace = make_workspace(session, slug="queue-wait")
        entry = MergeQueueEntry(
            workspace_id=workspace.id,
            pr_number=977,
            pr_url="https://github.com/o/r/pull/977",
            pr_head_branch="claude/x",
            source_branch="claude/x",
            head_sha="a" * 40,
            position=1,
            state=MergeQueueState.MERGED,
            detail="landed",
        )
        session.add(entry)
        session.commit()
        return entry.id


def test_the_fixture_reproduces_the_refusal(live_from_worktree):
    """The control: migrating from this worktree is still refused."""
    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        db_session.init_db()


def test_merge_queue_wait_reads_the_entry_from_a_worktree_with_an_unshipped_migration(
    live_from_worktree, capsys
):
    entry_id = _merged_entry(live_from_worktree)

    with mock.patch.object(
        merge_queue_cli, "_probe_server", return_value=HealthProbe(ServerHealth.UP)
    ):
        code = cli_main(["merge-queue", "wait", entry_id, "--poll-seconds", "0"])

    out, err = capsys.readouterr()
    assert code == 0, err
    assert out.startswith("merged")
    assert UNSHIPPED in err  # says it read without migrating
    assert UNSHIPPED not in _applied(live_from_worktree)


def test_a_read_only_mcp_call_reads_without_migrating(live_from_worktree):
    entry_id = _merged_entry(live_from_worktree)

    output = mcp_tools._run_tool(
        McpTool.MERGE_QUEUE_STATUS.value,
        {"entry_id": entry_id, "live": False},
        orchestrated=False,
        run_id="",
        allow_stale=False,
    )

    assert entry_id in output
    assert UNSHIPPED not in _applied(live_from_worktree)


def test_a_write_mcp_call_is_still_refused(live_from_worktree):
    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        mcp_tools._run_tool(
            McpTool.CREATE_TICKET.value, {}, orchestrated=False, run_id="", allow_stale=False
        )


def test_wait_on_a_database_never_migrated_exits_unreadable_not_stopped(live_from_worktree, capsys):
    with live_from_worktree.begin() as conn:
        conn.exec_driver_sql("DROP TABLE schema_migrations")

    with pytest.raises(SystemExit) as exited:
        cli_main(["merge-queue", "wait", "any-entry"])

    assert exited.value.code == merge_queue_cli.EXIT_WAIT_UNREADABLE
    assert "never been migrated" in capsys.readouterr().err


def test_wait_with_no_database_exits_unreadable_and_creates_none(tmp_path):
    missing = tmp_path / "gone/loregarden.db"
    engine = create_engine(f"sqlite:///{missing}")
    with mock.patch.object(db_session, "engine", engine):
        with pytest.raises(SystemExit) as exited:
            cli_main(["merge-queue", "wait", "any-entry"])

    assert exited.value.code == merge_queue_cli.EXIT_WAIT_UNREADABLE
    assert not missing.exists()


def test_wait_on_an_unknown_entry_is_a_usage_error_not_stopped(live_from_worktree):
    with mock.patch.object(
        merge_queue_cli, "_probe_server", return_value=HealthProbe(ServerHealth.UP)
    ):
        assert cli_main(["merge-queue", "wait", "no-such-entry"]) == EXIT_USAGE


# --- create_all is guarded too ----------------------------------------------
#
# `init_db` runs `create_all` before `apply_migrations`, so a branch that adds a
# model created its table in the live database before the migration guard was
# asked, and a branch that adds a model with no migration was never asked.

NEW_TABLE = "path_claims"


def test_a_worktree_may_not_create_tables_in_live(checkouts):
    primary, worktree = checkouts

    with pytest.raises(UnshippedMigrationError, match=NEW_TABLE):
        assert_may_create_tables(primary / "data/loregarden.db", [NEW_TABLE], code_root=worktree)


def test_the_primary_and_the_worktrees_own_copies_create_tables_freely(checkouts, tmp_path):
    primary, worktree = checkouts
    assert_may_create_tables(primary / "data/loregarden.db", [NEW_TABLE], code_root=primary)
    assert_may_create_tables(tmp_path / "copy/loregarden.db", [NEW_TABLE], code_root=worktree)
    assert_may_create_tables(
        worktree / "data/sandbox/loregarden.db", [NEW_TABLE], code_root=worktree
    )


@pytest.fixture
def live_missing_a_table(checkouts, schema_template) -> Iterator[Engine]:
    """Live data in the primary, migrated to main, lacking a table this build models."""
    primary, _ = checkouts
    engine = _live_at_main(primary, schema_template)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DROP TABLE {NEW_TABLE}")
    with mock.patch.object(db_session, "engine", engine):
        yield engine
    engine.dispose()


def _tables(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        return set(inspect(conn).get_table_names())


def test_init_db_from_a_worktree_refuses_before_create_all_adds_a_table(
    checkouts, live_missing_a_table
):
    _, worktree = checkouts
    before = _tables(live_missing_a_table)

    with mock.patch.object(migrations, "CODE_ROOT", worktree):
        with pytest.raises(UnshippedMigrationError, match=NEW_TABLE):
            db_session.init_db()

    assert _tables(live_missing_a_table) == before


def test_init_db_from_a_worktree_refuses_an_unshipped_migration_before_create_all(
    checkouts, live_missing_a_table
):
    """The convention-following branch: a new table *and* its migration. Nothing is written."""
    _, worktree = checkouts
    before = _tables(live_missing_a_table)
    branch = [*migrations.MIGRATIONS, (UNSHIPPED, lambda conn: None)]

    with (
        mock.patch.object(migrations, "CODE_ROOT", worktree),
        mock.patch.object(migrations, "MIGRATIONS", branch),
        mock.patch.object(shared_database_guard, "assert_may_create_tables"),
    ):
        with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
            db_session.init_db()

    assert _tables(live_missing_a_table) == before


def test_init_db_from_the_primary_still_creates_the_table(checkouts, live_missing_a_table):
    """The control: the same database, opened by the primary's own build, is created as before."""
    primary, _ = checkouts

    with mock.patch.object(migrations, "CODE_ROOT", primary):
        db_session.init_db()

    assert NEW_TABLE in _tables(live_missing_a_table)


# --- writers that must work from such a worktree open it unmigrated ---------
#
# `capacity run` holds the machine for a push, and in-process `mcp serve`
# answers an agent's tools. Both called `init_db`, so from a worktree whose
# branch adds a migration they died on the guard, though the rows they write
# are in tables main already has.


def test_open_db_from_a_worktree_opens_unmigrated_and_says_so(live_from_worktree):
    reports: list[str] = []

    db_session.open_db(reports.append)

    assert UNSHIPPED not in _applied(live_from_worktree)
    assert len(reports) == 1 and UNSHIPPED in reports[0]


def test_open_db_from_the_primary_still_migrates(checkouts, live_from_worktree):
    primary, _ = checkouts
    reports: list[str] = []

    with mock.patch.object(migrations, "CODE_ROOT", primary):
        db_session.open_db(reports.append)

    assert UNSHIPPED in _applied(live_from_worktree)
    assert reports == []


def test_open_db_reports_a_refused_database_it_cannot_read_rather_than_raising(
    live_from_worktree,
):
    """R6: a refused-and-unreadable database is reported, not raised.

    This asserted a propagating `DatabaseNotReadable` when #1004 shipped, which
    was safe while only `capacity run` and in-process `mcp serve` reached here.
    R6 routes server boot through `open_db` too, and an uncaught raise at
    `main.py` takes down every agent run on the machine — so both facts now go
    through `report` and the caller continues against a schema it cannot query,
    whose statements fail loudly on their own.
    """
    with live_from_worktree.begin() as conn:
        conn.exec_driver_sql("DROP TABLE schema_migrations")
    reports: list[str] = []

    db_session.open_db(reports.append)

    assert len(reports) == 1 and "cannot read it either" in reports[0]
    assert UNSHIPPED in reports[0] or "is on branch" in reports[0]
    assert "schema_migrations" not in _tables(live_from_worktree)


def test_capacity_run_holds_the_machine_from_a_worktree_with_an_unshipped_migration(
    live_from_worktree, tmp_path, capsys
):
    args = build_parser().parse_args(
        ["capacity", "run", "--footprint", "light", "--label", "pytest", "--", "true"]
    )

    with (
        mock.patch.dict(os.environ, {capacity_cli.CALLER_CWD_ENV: str(tmp_path)}),
        mock.patch.object(capacity_cli, "run_holding", return_value=0) as held,
        pytest.raises(SystemExit) as exited,
    ):
        capacity_cli._run(args)

    assert exited.value.code == 0
    assert held.called
    assert UNSHIPPED in capsys.readouterr().err
    assert UNSHIPPED not in _applied(live_from_worktree)


def test_inprocess_mcp_serve_answers_from_a_worktree_and_opens_the_database_once(
    live_from_worktree, capsys
):
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    mcp_server._open_db_once.cache_clear()

    with (
        mock.patch.object(mcp_server, "USE_INPROCESS", True),
        mock.patch.object(db_session, "open_db", wraps=db_session.open_db) as opened,
    ):
        first = mcp_server._handle_stdio_line(request)
        second = mcp_server._handle_stdio_line(request)
    mcp_server._open_db_once.cache_clear()

    assert first["result"]["tools"] and second["result"]["tools"]
    assert opened.call_count == 1
    assert UNSHIPPED in capsys.readouterr().err
    assert UNSHIPPED not in _applied(live_from_worktree)


# --- the primary checkout, parked on a branch, may not migrate live ---------
#
# F6 (lg-carry-product-824). `_shared_from_worktree` exempted the primary
# checkout by construction — `primary == worktree -> return False` — and the
# primary checkout is the one that boots the live server, and the one
# `ensure_ticket_branch`, the worktree-off fallbacks and the editor park on
# ticket branches. So the only checkout the guard exempted is the only one that
# both boots live and gets switched off main.
#
# Arm W (above) stays exactly as #438 shipped it. Arm P is asked here.

PARKED = "parked-on-a-ticket"

#: UX-1's capped id list, as these tests read it: at most three named, then the
#: rest counted. `{total}` is the total UNSHIPPED — `loregarden db init` asks
#: with every registered id pending, and naming 287 in a refusal about 2
#: migrations misleads.
CAPPED_IDS = ("0101_one", "0102_two", "0103_three", "0104_four", "0105_five")


def _refusal(ids: str, database: Path, primary: Path, branch_clause: str) -> str:
    """UX-1's template, verbatim, with one swapped `{branch_clause}`.

    Written once here for the same reason the guard writes it once: three
    separately spelled messages drift, and the drift is invisible until an
    operator reads the one that was not updated.
    """
    return (
        f"Refusing to apply {ids} to the shared database {database}: the primary checkout "
        f"{primary} {branch_clause}, and origin/main does not ship them yet. Applied now, live "
        "would carry ids main cannot read, and every write from a main build would be refused "
        "until this branch merges. Put the primary checkout back on main "
        f"(`git -C {primary} checkout main`), or test against a copy (`task sandbox`). "
        "If it has merged, `git fetch origin` and retry."
    )


@pytest.fixture
def parked_primary(checkouts) -> tuple[Path, Path]:
    """The primary checkout switched off main, where `ensure_ticket_branch` leaves it."""
    primary, worktree = checkouts
    _git(primary, "checkout", "-q", "-b", PARKED)
    return primary, worktree


@pytest.fixture
def live(checkouts) -> Path:
    """The file `config.DEFAULT_DATABASE_URL` names under the primary checkout.

    Resolved the way the guard is required to resolve it (R1.1) rather than
    spelled a second time — and then checked against the literal path, so the
    test is not merely agreeing with itself.
    """
    primary, _ = checkouts
    database = resolve_sqlite_path(DEFAULT_DATABASE_URL, primary)
    assert database == primary / "data/loregarden.db"
    return database


def _guard_git_spy(events: list[str]):
    """Record every git call the guard module itself makes, in order.

    Only the ledger reads: `primary_checkout` and `read_tree` reach git through
    their own modules' `run_git`, so what lands here is the 138-`git show` step
    UX-3 is about.
    """
    real = shared_database_guard.run_git

    def recorded(args, **kwargs):
        events.append("git:" + " ".join(args))
        return real(args, **kwargs)

    return mock.patch.object(shared_database_guard, "run_git", recorded)


class _OrderedLog(logging.Handler):
    """Log records interleaved with the git calls, so order can be asserted."""

    def __init__(self, events: list[str]) -> None:
        super().__init__(level=logging.WARNING)
        self._events = events

    def emit(self, record: logging.LogRecord) -> None:
        self._events.append("log:" + record.getMessage())


def test_a_parked_primary_checkout_may_not_apply_an_unshipped_migration_to_live(
    parked_primary, live
):
    """AC 1 / UX-1, named by `loregarden_record_fix_coverage`: the whole message.

    Equality, not `match`: a refusal that names the branch but drops the
    substituted command, or reworded half the explanation, satisfies every
    substring assertion and still fails the operator who has to type something.
    """
    primary, _ = parked_primary

    with pytest.raises(UnshippedMigrationError) as refused:
        assert_may_migrate(live, [SHIPPED, UNSHIPPED], code_root=primary)

    assert str(refused.value) == _refusal(UNSHIPPED, live, primary, f"is on branch {PARKED}")
    # The command is substituted, not a placeholder (UX-1).
    assert f"`git -C {primary} checkout main`" in str(refused.value)
    # Only the unshipped id is named; SHIPPED is not a reason to refuse.
    assert SHIPPED not in str(refused.value).split(" to the shared database")[0]


def test_a_parked_primary_may_apply_what_main_ships(parked_primary, live):
    """AC 2: being off main is not the offence — shipping is. Arm W behaves this way."""
    primary, _ = parked_primary
    assert_may_migrate(live, [SHIPPED], code_root=primary)
    assert_may_migrate(live, [SHIPPED_VERSIONED], code_root=primary)


def test_a_primary_on_main_pays_for_no_origin_main_blob_read(checkouts, live):
    """UX-3: the cheap branch read is asked first, so main performs no `git show`.

    Kills the mutation that reads the ledger first and only then asks which
    branch it is on: that answers every case correctly and costs main 3.8s of
    `git show` at every boot.
    """
    primary, _ = checkouts
    events: list[str] = []

    with _guard_git_spy(events):
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)

    assert not [event for event in events if "origin/main:" in event], events
    assert events == []


def test_the_warning_line_comes_before_the_ledger_read_on_a_parked_primary(parked_primary, live):
    """UX-3 / R4: the slow step has a line, and the line is logged before it.

    A warning emitted *after* the ledger read is the defect UX-3 exists to
    prevent — four seconds of silence in server boot reads as a hang — and it
    passes any test that only asserts the line was logged.
    """
    primary, _ = parked_primary
    events: list[str] = []
    logger = logging.getLogger("loregarden.db.shared_database_guard")
    handler = _OrderedLog(events)
    logger.addHandler(handler)
    try:
        with _guard_git_spy(events), pytest.raises(UnshippedMigrationError):
            assert_may_migrate(live, [UNSHIPPED], code_root=primary)
    finally:
        logger.removeHandler(handler)

    expected = (
        f"log:Primary checkout {primary} is on {PARKED}, not main — checking whether its "
        f"migrations are shipped before touching {live}."
    )
    assert expected in events, events
    ledger_reads = [index for index, event in enumerate(events) if "origin/main:" in event]
    assert ledger_reads, "the ledger was never read, so this asserts nothing about order"
    assert events.index(expected) < ledger_reads[0]


def test_a_detached_primary_checkout_refuses_with_the_detached_clause(parked_primary, live):
    """R2, second reading of HEAD: `read_tree` reports branch "" when HEAD is detached."""
    primary, _ = parked_primary
    _git(primary, "checkout", "-q", "--detach", "HEAD")

    with pytest.raises(UnshippedMigrationError) as refused:
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)

    assert str(refused.value) == _refusal(
        UNSHIPPED, live, primary, "has a detached HEAD (no branch)"
    )


@pytest.fixture
def primary_whose_branch_cannot_be_read(parked_primary) -> Path:
    """A real primary checkout whose `git status` fails while its topology still reads.

    Not a mock: a directory where `.git/index` belongs makes `git status` exit
    non-zero ("unable to map index file"), which is what `read_tree` classifies
    as unreadable, while `rev-parse --git-common-dir` still answers — so
    `primary_checkout` succeeds and the branch read is the thing that failed.
    """
    primary, _ = parked_primary
    index = primary / ".git/index"
    index.unlink()
    index.mkdir()
    return primary


def test_a_primary_whose_branch_cannot_be_read_refuses_rather_than_guessing(
    primary_whose_branch_cannot_be_read, live
):
    """AC 3 / R2, third reading: unreadable fails CLOSED, carrying git's own words.

    The failure this mirrors is `bun install --frozen-lockfile` with no
    lockfile: a strictness flag whose input is absent resolves afresh and exits
    0. An unreadable branch must refuse, not fall through to "probably main".
    """
    primary = primary_whose_branch_cannot_be_read

    with pytest.raises(UnshippedMigrationError) as refused:
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)

    message = str(refused.value)
    head, _, tail = message.partition("could not be asked which branch it is on (")
    assert head == (
        f"Refusing to apply {UNSHIPPED} to the shared database {live}: "
        f"the primary checkout {primary} "
    )
    words, _, rest = tail.partition(")")
    # git's own words, not a paraphrase — whatever git said, it is not empty.
    assert words.strip(), message
    assert rest.startswith(", and origin/main does not ship them yet.")


def test_the_refusal_names_at_most_three_ids_and_counts_the_unshipped_rest(parked_primary, live):
    """UX-1's cap. `{total}` is the unshipped total (5), never the pending total (6)."""
    primary, _ = parked_primary

    with pytest.raises(UnshippedMigrationError) as refused:
        assert_may_migrate(live, [SHIPPED, *CAPPED_IDS], code_root=primary)

    assert str(refused.value) == _refusal(
        f"{CAPPED_IDS[0]}, {CAPPED_IDS[1]}, {CAPPED_IDS[2]} and 2 more (5 total)",
        live,
        primary,
        f"is on branch {PARKED}",
    )


def test_a_parked_primary_migrates_every_copy_of_live_freely(parked_primary, tmp_path):
    """AC 2 / R1.1: identity, never containment.

    Containment would refuse `data/cli-main-build` — the detached worktree
    pinned to origin/main that `refuse_primary_checkout_write` names as its own
    remedy — and every `task sandbox` copy under `data/`.
    """
    primary, _ = parked_primary
    for database in (
        primary / "data/cli-main-build/data/loregarden.db",
        primary / "data/sandbox/loregarden.db",
        primary / "data/instances/branch-x/loregarden.db",
        tmp_path / "copy/loregarden.db",
    ):
        assert_may_migrate(database, [UNSHIPPED], code_root=primary)


def test_a_parked_primary_may_not_migrate_a_second_name_for_live(parked_primary, live):
    """R1.1: asked as `(st_dev, st_ino)` identity, which a hardlink shares.

    Kills the resolved-string comparison. It is correct on every path these
    tests could otherwise construct, and wrong on the one that matters: a
    second name reaching the one live file.
    """
    primary, _ = parked_primary
    hardlink = primary / "data/also-live.db"
    os.link(live, hardlink)

    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        assert_may_migrate(hardlink, [UNSHIPPED], code_root=primary)


def test_a_parked_primary_still_creates_tables_as_before(parked_primary, live):
    """R1.5 / out_of_scope 1: arm P is migrations only.

    Widening the shared predicate naively also refuses `create_all` from a
    primary parked on any branch that adds a model — routine here — with no
    decided message, and R6 then leaves the server serving a schema it crashes
    querying. Deliberately left to its own ticket.
    """
    primary, _ = parked_primary
    assert_may_create_tables(live, [NEW_TABLE], code_root=primary)


def test_a_parked_primary_refuses_when_origin_main_is_missing(parked_primary, live):
    """AC 3 / R8.2: no ref to read means no answer, which is a refusal."""
    primary, _ = parked_primary
    _git(primary, "update-ref", "-d", "refs/remotes/origin/main")

    with pytest.raises(UnshippedMigrationError, match="cannot tell"):
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)


def test_a_parked_primary_refuses_when_the_ledger_blob_is_unreadable(parked_primary, live):
    """AC 3 / R8.2: origin/main exists and does not carry the ledger module."""
    primary, _ = parked_primary
    _git(primary, "rm", "-q", "server/loregarden/db/migration_ids.py")
    _git(primary, "commit", "-q", "-m", "no ledger")
    _git(primary, "update-ref", "refs/remotes/origin/main", "HEAD")

    with pytest.raises(UnshippedMigrationError, match="cannot tell"):
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)


def test_a_migration_from_a_directory_with_no_repository_refuses(tmp_path):
    """AC 3 / R8.2: a topology that cannot be read refuses rather than guessing.

    `primary_checkout` raises for this, but the assertion belongs on the
    migration entry point too: the guard's order (R1.4) puts the identity test
    first, and a rearrangement that answers "not live" before asking about the
    repository would pass silently.
    """
    outside = tmp_path / "not-a-repo"
    outside.mkdir()

    with pytest.raises(UnshippedMigrationError):
        assert_may_migrate(outside / "data/loregarden.db", [UNSHIPPED], code_root=outside)


def test_the_verdict_is_the_repositorys_not_the_machines(parked_primary, live, monkeypatch):
    """AC 7 / R8.3: the ambient environment cannot change the answer.

    Set the way a developer's shell sets it — a `LOREGARDEN_DATABASE_URL`
    pointing somewhere else, a repo root that is not this one, and the GIT_DIR
    and GIT_WORK_TREE git exports into any hook — the refusal is identical.
    OpenDuet asks `docker compose config` with `--env-file /dev/null` for the
    same reason.
    """
    primary, worktree = parked_primary
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", "sqlite:///tmp/somewhere-else.db")
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(worktree))
    monkeypatch.setenv("GIT_DIR", str(worktree / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(worktree))

    with pytest.raises(UnshippedMigrationError) as refused:
        assert_may_migrate(live, [UNSHIPPED], code_root=primary)

    assert str(refused.value) == _refusal(UNSHIPPED, live, primary, f"is on branch {PARKED}")


def test_a_database_that_is_not_live_is_not_refused_whatever_the_branch(parked_primary, tmp_path):
    """R1.6: `LOREGARDEN_DATABASE_URL` pointing elsewhere means the target is not live."""
    primary, _ = parked_primary
    assert_may_migrate(tmp_path / "elsewhere/loregarden.db", [UNSHIPPED], code_root=primary)


# --- the two call sites the refusal had to be taught to land in -------------
#
# Both verified by reading the code, not imagined. `cli/init_db.py` removes the
# database files at :36 and calls `init_db` at :43, so a refusal that only
# reaches `init_db` turns "poisons live" into "destroys live". `main.py:252`
# calls `init_db()` bare, so the same raise that correctly refuses a CLI call
# takes down every agent run on the machine.


@pytest.fixture
def live_from_a_parked_primary(parked_primary, schema_template) -> Iterator[Engine]:
    """Live data in the primary, migrated to main; the primary parked on a branch
    whose build also carries UNSHIPPED. The whole hazard, in one fixture."""
    primary, _ = parked_primary
    engine = _live_at_main(primary, schema_template)
    branch = [*migrations.MIGRATIONS, (UNSHIPPED, lambda conn: None)]
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(migrations, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(db_session, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(migrations, "CODE_ROOT", primary))
        stack.enter_context(mock.patch.object(db_session, "engine", engine))
        yield engine
    engine.dispose()


def test_init_db_from_a_parked_primary_is_refused(live_from_a_parked_primary):
    """The control for everything below: the guard is reached through `init_db`."""
    with pytest.raises(UnshippedMigrationError, match=UNSHIPPED):
        db_session.init_db()
    assert UNSHIPPED not in _applied(live_from_a_parked_primary)


def test_open_db_from_a_parked_primary_opens_unmigrated_and_says_so(
    live_from_a_parked_primary,
):
    """R6: the path boot is routed through already catches and reports."""
    reports: list[str] = []

    db_session.open_db(reports.append)

    assert UNSHIPPED not in _applied(live_from_a_parked_primary)
    assert len(reports) == 1 and UNSHIPPED in reports[0]


def test_server_boot_from_a_parked_primary_refuses_the_migration_without_dying(
    live_from_a_parked_primary, caplog
):
    """AC 1 / AC 4 / R6: "refuse" at boot is *not applied and logged*, not exit.

    `main.py:252` has no handler. An uncaught raise there takes down every
    agent run on this machine, so boot reaches the guard through the path that
    catches `UnshippedMigrationError` and serves the database unmigrated — and
    the refusal still has to be audible at warning or above.
    """
    from loregarden import main as server_main

    with (
        mock.patch.object(server_main, "engine", live_from_a_parked_primary),
        mock.patch.object(server_main, "drop_retired_tables"),
        mock.patch.object(server_main, "seed_database"),
        mock.patch.object(server_main, "mark_booted"),
        mock.patch.object(server_main, "_recover_previous_boot"),
        mock.patch.object(server_main, "remember_running_build"),
        caplog.at_level(logging.WARNING),
    ):
        server_main._prepare_database_and_recover()

    assert UNSHIPPED not in _applied(live_from_a_parked_primary)
    assert [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING and UNSHIPPED in record.getMessage()
    ], caplog.text


def _ledger_rows(database: Path) -> int:
    import sqlite3

    with sqlite3.connect(database) as conn:
        return conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]


@pytest.fixture
def db_init_against_live(live_from_a_parked_primary, parked_primary, monkeypatch) -> Path:
    """`loregarden db init` resolving to the parked primary's live database.

    Config comes from the environment, as `cli/init_db.sqlite_db_path` reads it;
    the ambient values are replaced rather than inherited, so the verdict is the
    repository's (AC 7).
    """
    primary, _ = parked_primary
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(primary))
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", DEFAULT_DATABASE_URL)
    return primary / "data/loregarden.db"


def test_db_init_from_a_parked_primary_keeps_the_database_it_may_not_recreate(
    db_init_against_live,
):
    """UX-2(a) / R5: asked BEFORE `remove_sqlite_files`, not before `init_db`.

    With the guard at `init_db` alone this deletes the live control-plane
    database and then refuses to recreate it — strictly worse than the hole it
    closes. The assertion is the file and its ledger, not the exception.
    """
    from loregarden.cli import init_db as init_db_cli

    before = _ledger_rows(db_init_against_live)
    assert before, "the fixture must start with a migrated live database"
    # Whatever sidecars the live engine already has, so the assertion below is
    # "removed nothing" rather than "the fixture happened to have none": a -wal
    # the guard found is a -wal it must leave, and `remove_sqlite_files` takes
    # all three.
    sidecars = {
        suffix: Path(f"{db_init_against_live}{suffix}").is_file()
        for suffix in ("-wal", "-shm", "-journal")
    }
    assert sidecars["-wal"], "the fixture's live engine must leave a -wal to be kept"

    # Not `match=UNSHIPPED`: the pre-removal call asks with the FULL registered id
    # list (R5.1), and in this fixture origin/main ships only `0001_shipped`, so every
    # registered id is unshipped and UX-1's three-id cap names the first three. The
    # arm and the branch are what this asserts; which ids are named is pinned by
    # `test_the_refusal_names_at_most_three_ids_and_counts_the_unshipped_rest`.
    with pytest.raises(UnshippedMigrationError, match=f"is on branch {PARKED}"):
        init_db_cli._initialize(empty=True)

    assert db_init_against_live.is_file()
    assert _ledger_rows(db_init_against_live) == before
    for suffix, existed in sidecars.items():
        assert Path(f"{db_init_against_live}{suffix}").is_file() == existed


def test_nothing_lets_db_init_apply_it_anyway(db_init_against_live, monkeypatch):
    """UX-2(c): no flag, no env var, no prompt. The missing control is decided.

    `--allow-stale` covers a different question (`refuse_stale_write`) and is
    not extended to this arm; a bypass added later trips this.
    """
    from loregarden.cli import init_db as init_db_cli

    with pytest.raises(SystemExit):
        build_parser().parse_args(["db", "init", "--allow-stale"])

    for name, value in (
        ("LOREGARDEN_ALLOW_STALE", "1"),
        ("LOREGARDEN_ALLOW_UNSHIPPED_MIGRATIONS", "1"),
        ("LOREGARDEN_SKIP_SHARED_DATABASE_GUARD", "1"),
    ):
        monkeypatch.setenv(name, value)
    before = _ledger_rows(db_init_against_live)

    # Not `match=UNSHIPPED`: the pre-removal call asks with the FULL registered id
    # list (R5.1), and in this fixture origin/main ships only `0001_shipped`, so every
    # registered id is unshipped and UX-1's three-id cap names the first three. The
    # arm and the branch are what this asserts; which ids are named is pinned by
    # `test_the_refusal_names_at_most_three_ids_and_counts_the_unshipped_rest`.
    with pytest.raises(UnshippedMigrationError, match=f"is on branch {PARKED}"):
        init_db_cli._initialize(empty=True)

    assert _ledger_rows(db_init_against_live) == before


# --- the migrator the deployment runs is pinned by a test ------------------
#
# AC 5 / R8.1. OpenDuet asserts the literal command string in its deployment
# manifest (`'"bun", "scripts/migrate.ts"'`) because `drizzle-kit` "will skip a
# migration stamped below what the database has already recorded and still
# report success". The analogue here is that every surface which applies
# migrations funnels through `apply_migrations`, which asks the guard: the
# census is ASSERTED rather than assumed, so a new caller fails this test
# instead of quietly becoming a hole.

#: Every non-test module that may call `init_db`, `open_db`, `apply_migrations`
#: or `apply_pending`, with what it is. Read from the tree on 2026-12-16.
MIGRATION_SURFACES = {
    "loregarden/main.py": "server boot (`_prepare_database_and_recover`)",
    "loregarden/cli/mcp_tools.py": "`mcp call`, on a write",
    "loregarden/cli/init_db.py": "`loregarden db init`",
    "loregarden/cli/sandbox.py": "`loregarden sandbox`",
    "loregarden/cli/survey.py": "`loregarden survey import-legacy`",
    "loregarden/cli/capacity.py": "`capacity run`, through `open_db`",
    "loregarden/cli/mcp_server.py": "in-process `mcp serve`, through `open_db`",
    "loregarden/db/session.py": "`init_db` / `open_db` themselves",
    "loregarden/db/migrations.py": "the guarded path itself",
}

#: The deployment line. `scripts/dev-server.sh` is what starts the live server,
#: and it boots `loregarden.main` — there is no container, compose file or
#: Taskfile migrate command in this tree, and the absence is asserted below so
#: that adding one which bypasses the guard trips this test.
DEPLOYMENT_LINE = "exec uv run python -m loregarden.dev_supervisor"

_MIGRATOR_CALL = re.compile(r"\b(init_db|open_db|apply_migrations|apply_pending)\(")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_every_surface_that_migrates_goes_through_the_guarded_path():
    """AC 5, named by `loregarden_record_fix_coverage`.

    Four assertions, each of which fails for its own reason:
    the census of callers, the single caller of `apply_pending`, the literal
    deployment command, and the absence of a second migrate entry point.
    """
    root = _repo_root()
    server = root / "server"
    callers = {
        str(path.relative_to(server))
        for path in sorted(server.glob("loregarden/**/*.py"))
        if _MIGRATOR_CALL.search(
            "\n".join(
                line
                for line in path.read_text().splitlines()
                if not line.lstrip().startswith("def ")
            )
        )
    }
    assert callers <= set(MIGRATION_SURFACES), (
        "a new surface applies migrations; route it through `apply_migrations` and name it here: "
        f"{sorted(callers - set(MIGRATION_SURFACES))}"
    )
    assert set(MIGRATION_SURFACES) - callers == set(), (
        "a named surface no longer migrates; drop it from the census deliberately: "
        f"{sorted(set(MIGRATION_SURFACES) - callers)}"
    )

    # `apply_pending` writes without asking anything: its one non-test caller is
    # `apply_migrations`, which asks the guard first.
    appliers = {
        str(path.relative_to(server))
        for path in sorted(server.glob("loregarden/**/*.py"))
        if "apply_pending(" in path.read_text()
    }
    assert appliers == {"loregarden/db/migrations.py", "loregarden/db/migrations_runner.py"}

    assert DEPLOYMENT_LINE in (root / "scripts/dev-server.sh").read_text()

    containers = [
        str(path.relative_to(root))
        for pattern in ("Dockerfile*", "docker-compose*.y*ml", "compose*.y*ml")
        for path in root.glob(pattern)
    ]
    assert containers == [], (
        "a container entry point now exists; assert the migrate command it runs, or it can "
        f"revert to a plainer migrator: {containers}"
    )
    taskfile = (root / "Taskfile.yml").read_text()
    assert "migrate" not in taskfile and "db init" not in taskfile, (
        "Taskfile.yml now has a migrate command; assert that it reaches `apply_migrations`"
    )


def test_apply_migrations_is_what_every_surface_reaches(tmp_path):
    """The other half of the census: the funnel actually asks the guard.

    `test_apply_migrations_consults_the_guard_before_migrating` pins the call;
    this pins that `init_db` and `open_db` reach it rather than migrating
    themselves.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    with mock.patch.object(db_session, "engine", engine):
        with mock.patch.object(migrations, "apply_pending", return_value=[]) as applied:
            db_session.init_db()
    assert applied.called


# --- test-break: implementations that pass everything above ----------------


def test_a_parked_primary_with_nothing_pending_asks_git_nothing(parked_primary, live):
    """Cheapest-first (R1.4) at the top of the function, not just inside the arm.

    An arm that reads the branch — or the ledger — before checking there is
    anything to apply is correct about every refusal and charges every caller
    with nothing pending for it.
    """
    primary, _ = parked_primary
    events: list[str] = []

    with _guard_git_spy(events):
        assert_may_migrate(live, [], code_root=primary)
        assert_may_migrate(None, [UNSHIPPED], code_root=primary)

    assert events == []


def test_db_init_asks_with_every_registered_id_not_with_what_the_file_still_needs(
    db_init_against_live, live_from_a_parked_primary
):
    """R5.1: the pre-removal call passes the FULL registered id list as `pending`.

    A file about to be deleted has everything pending by definition. An
    implementation that asks the guard with the ids the *existing* file has not
    applied passes `test_db_init_from_a_parked_primary_keeps_the_database…`
    whenever the unshipped migration happens to be unapplied — and silently
    deletes live the moment it is already applied, which is precisely the state
    a parked primary's own earlier run leaves behind.
    """
    from loregarden.cli import init_db as init_db_cli

    with live_from_a_parked_primary.begin() as conn:
        conn.exec_driver_sql("INSERT INTO schema_migrations (id) VALUES (?)", (UNSHIPPED,))
    before = _ledger_rows(db_init_against_live)

    # Not `match=UNSHIPPED`: the pre-removal call asks with the FULL registered id
    # list (R5.1), and in this fixture origin/main ships only `0001_shipped`, so every
    # registered id is unshipped and UX-1's three-id cap names the first three. The
    # arm and the branch are what this asserts; which ids are named is pinned by
    # `test_the_refusal_names_at_most_three_ids_and_counts_the_unshipped_rest`.
    with pytest.raises(UnshippedMigrationError, match=f"is on branch {PARKED}"):
        init_db_cli._initialize(empty=True)

    assert db_init_against_live.is_file()
    assert _ledger_rows(db_init_against_live) == before


@pytest.fixture
def unmigrated_live_from_a_parked_primary(parked_primary) -> Iterator[Engine]:
    """The same hazard as `live_from_a_parked_primary`, but live was never migrated.

    The `checkouts` fixture leaves `data/loregarden.db` as an empty file, which
    is what the live path looks like on a first boot, after a `rm`, or after a
    restore of a file that never carried `schema_migrations`. Built in a fixture
    so a setup failure cannot read as the behaviour under test.
    """
    primary, _ = parked_primary
    database = primary / "data/loregarden.db"
    engine = create_engine(f"sqlite:///{database}")
    assert not inspect(engine).has_table("schema_migrations")
    branch = [*migrations.MIGRATIONS, (UNSHIPPED, lambda conn: None)]
    with ExitStack() as stack:
        stack.enter_context(mock.patch.object(migrations, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(db_session, "MIGRATIONS", branch))
        stack.enter_context(mock.patch.object(migrations, "CODE_ROOT", primary))
        stack.enter_context(mock.patch.object(db_session, "engine", engine))
        yield engine
    engine.dispose()


def test_server_boot_from_a_parked_primary_survives_an_unmigrated_live_database(
    unmigrated_live_from_a_parked_primary, caplog
):
    """R6 / UX-3: a refusal at boot is logged, never an uncaught raise.

    `open_db` catches `UnshippedMigrationError` and then calls
    `open_db_for_read`, which raises `DatabaseNotReadable` when the database it
    was handed has no `schema_migrations` table. Nothing at `main.py` catches
    that, so on a parked primary whose live database was never migrated boot
    dies instead of refusing — taking down every agent run on the machine,
    which is the exact failure R6 exists to prevent.
    """
    from loregarden import main as server_main

    with (
        mock.patch.object(server_main, "engine", unmigrated_live_from_a_parked_primary),
        mock.patch.object(server_main, "drop_retired_tables"),
        mock.patch.object(server_main, "seed_database"),
        mock.patch.object(server_main, "mark_booted"),
        mock.patch.object(server_main, "_recover_previous_boot"),
        mock.patch.object(server_main, "remember_running_build"),
        caplog.at_level(logging.WARNING),
    ):
        server_main._prepare_database_and_recover()

    assert [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING and PARKED in record.getMessage()
    ], caplog.text
