import sqlite3
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path

from loregarden.config import settings

# Imported for its side effect: a Ticket's block reason is stored without
# terminal escape codes, whichever writer sets it.
from loregarden.db.block_text_guard import store_readable_reason  # noqa: F401

# Same side effect, on every session's flush: a closed ticket's stages are closed.
from loregarden.db.closed_workflow_guard import CLOSED_WITH_TICKET  # noqa: F401

# Same, for the Ticket flush: every criterion has its stable id.
from loregarden.db.criterion_id_guard import ids_before_flush  # noqa: F401
from loregarden.db.enum_integrity import report_unreadable_enum_values

# Same, for the Ticket flush: an integration point's subtree stays in one workspace.
from loregarden.db.integration_subtree_guard import IntegrationSubtreeWorkspaceError  # noqa: F401
from loregarden.db.migrations import MIGRATIONS, apply_migrations, assert_may_change_schema

# Same, for the AgentRun flush: a run that ends keeps a record of what it did.
from loregarden.db.run_digest_writer import keep_digests  # noqa: F401
from loregarden.db.shared_database_guard import UnshippedMigrationError

# Same, for the Ticket flush: a brick with any started stage gains no children.
from loregarden.db.started_brick_children_guard import StartedBrickChildRefused  # noqa: F401

# Imported for its side effect: registering the WorkflowInstance mapper events
# that refuse a pin to a template version with no terminal stage. Kept here so
# every process that opens a session — app, tests, CLI — has the guard armed.
from loregarden.db.workflow_pin_guard import WorkflowPinWithoutTerminalStageError  # noqa: F401

# Same, for the Workspace mapper: a temp-directory repo is refused in the live database.
from loregarden.db.workspace_repo_guard import TempRepoInLiveDatabaseError  # noqa: F401

# Same, on every engine: a write lock held past a threshold is logged with its holder.
from loregarden.db.write_lock_hold import WARN_AFTER_SECONDS  # noqa: F401
from loregarden.services.path_resolve import (
    is_under_icloud,
    resolve_icloud_root,
    resolve_sqlite_path,
    sqlite_url_for_path,
)
from sqlalchemy import Connection, event, text
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

#: What a checkpointed WAL (or a DELETE-mode journal) is truncated back to.
JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024


def _sqlite_url(url: str) -> str:
    db_path = resolve_sqlite_path(url, settings.repo_root)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite_url_for_path(db_path)


def _db_path_from_engine_url(url: str) -> Path | None:
    if not url.startswith("sqlite:///"):
        return None
    return Path(url.removeprefix("sqlite:///"))


def create_app_engine(url: str) -> Engine:
    """An engine whose pool never makes a request wait for a connection.

    See ``Settings.db_pool_size`` for why: a request that has finished its
    endpoint still holds its connection while it waits for a thread, so any
    ceiling can be reached by requests that only a free thread would release.
    """
    return create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 30.0},
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


engine = create_app_engine(_sqlite_url(settings.database_url))


@event.listens_for(Engine, "connect")
def _enforce_foreign_keys(dbapi_connection, _connection_record) -> None:
    """Honour the foreign keys the schema declares.

    SQLite defaults this off, per connection — so every reference in the schema
    was documentation rather than a guarantee, and a delete path that missed a
    child table left rows pointing at nothing instead of failing.

    Registered on ``Engine`` rather than on this module's engine so that every
    SQLite connection in the process gets it, including the per-test engines the
    suite builds and any engine opened by a script. A pragma that only some
    connections set is worse than none: it makes enforcement depend on which
    code path opened the connection.

    ``apply_migrations`` turns it back off for the length of a migration run,
    where rebuilding a table means dropping one every dependant references.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _connection_db_path(cursor) -> Path | None:
    """The file THIS connection has open, from the connection itself.

    Not from the module engine's URL, which is what this used to read: a second
    engine — a script, a worker, a per-test database — would have been judged by
    the singleton's path and configured for a file it had never opened.
    """
    cursor.execute("PRAGMA database_list")
    for _seq, name, filename in cursor.fetchall():
        # An in-memory database reports an empty filename, and has no path to
        # judge — it falls through to the default journal mode, correctly.
        if name == "main" and filename:
            return Path(filename)
    return None


@event.listens_for(Engine, "connect")
def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
    """Journal mode and lock patience, on every connection in the process.

    Registered on ``Engine`` for the same reason as the foreign-key listener
    above, whose docstring says it plainly: a pragma only some connections set is
    worse than none. This one was on the module's engine instance, so a script,
    a worker or a per-test engine enforced foreign keys while silently falling
    back to the driver's 5-second lock timeout instead of 30.

    That matters here because several agents work in sibling worktrees of one
    repository at once, so multi-writer contention on a single SQLite file is
    the normal operating condition. A run has already been lost to it
    (lg-workflow-integrity-687).
    """
    cursor = dbapi_connection.cursor()
    db_path = _connection_db_path(cursor)
    icloud_root = resolve_icloud_root(settings.icloud_root)
    if db_path and is_under_icloud(db_path, icloud_root):
        # iCloud Drive + WAL sidecars cause sync conflicts; prefer DELETE journal there.
        cursor.execute("PRAGMA journal_mode=DELETE")
        cursor.execute("PRAGMA synchronous=FULL")
    else:
        cursor.execute("PRAGMA journal_mode=WAL")
    # A checkpoint rewinds the WAL but never shrinks the file: without a limit
    # it stays the size of its largest burst forever (759 MB on 2026-12-07,
    # against a 10.5 GB database). With one, SQLite truncates it back to this
    # after each checkpoint that resets it. Also bounds a DELETE-mode journal.
    cursor.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT_BYTES}")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


def init_db() -> None:
    # Before `create_all`, which would otherwise add a worktree branch's new
    # tables to the shared database ahead of the guard in `apply_migrations`.
    assert_may_change_schema(engine, SQLModel.metadata.tables)
    SQLModel.metadata.create_all(engine)
    apply_migrations(engine)
    # After migrations, so a value the migrations were meant to convert is not
    # reported as corruption. Logs and continues: refusing to boot over one bad
    # row would take the control plane down harder than the bad row does.
    report_unreadable_enum_values(engine)


class DatabaseNotReadable(RuntimeError):
    """The database a read-only command opened has no schema this build can read."""


def open_db_for_read() -> list[str]:
    """Check the database can be read, creating and migrating nothing.

    For commands that only read. `init_db` migrates whatever it opens, so a read
    from a worktree whose branch adds a migration reached `shared_database_guard`
    and was refused, though it had nothing to write. Reading needs no migration:
    a column the read needs and the database lacks fails the query itself, loudly.

    Raises `DatabaseNotReadable` when there is no database file or it was never
    migrated, rather than creating one: an empty schema would answer every read
    with "nothing", which is not the same answer as "there is no database here".
    Returns the migration ids this build carries that the database has not
    applied, for the caller to report.
    """
    database = _db_path_from_engine_url(str(engine.url))
    if database is not None and not database.is_file():
        raise DatabaseNotReadable(f"no database at {database}")
    with engine.connect() as conn:
        has_ledger = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'")
        ).first()
        if has_ledger is None:
            raise DatabaseNotReadable(
                f"{engine.url.database} has never been migrated (no schema_migrations "
                "table); start the server or run `loregarden db init` first"
            )
        applied = {row[0] for row in conn.execute(text("SELECT id FROM schema_migrations"))}
    return [mid for mid, _ in MIGRATIONS if mid not in applied]


def open_db(report: Callable[[str], None]) -> None:
    """Migrate what this build may; where the guard refuses, open the database as it is.

    For commands that write and must still work from a worktree whose branch
    adds a migration main does not ship: `capacity run` (a push holding the
    machine) and in-process `mcp serve`. `init_db` refuses them there, though
    the rows they write are in tables main already has. The guard runs before
    anything is written (`assert_may_change_schema`), so a refusal leaves the
    database untouched; this then opens it unmigrated through
    `open_db_for_read`, which still refuses a database it cannot read, and says
    so through ``report``. A statement that needs an unapplied migration fails
    on its own, loudly.

    A refused database can also be *unreadable* — no file, or no
    `schema_migrations` table, which is what a parked primary checkout's live
    database looks like on a first boot, after a `rm`, or after restoring a file
    that never carried the ledger. `open_db_for_read` raises `DatabaseNotReadable`
    there, and server boot calls this with no handler of its own
    (lg-carry-product-824, R6): an uncaught raise would take down every agent run
    on the machine. So both facts — the refusal and the unreadable state — go
    through ``report`` instead, which at boot logs at warning. The caller then
    continues against a database it cannot query, and the statements that need the
    missing schema fail on their own, loudly.
    """
    try:
        init_db()
    except UnshippedMigrationError as refused:
        try:
            pending = open_db_for_read()
        except DatabaseNotReadable as unreadable:
            report(
                "did not migrate the shared database and cannot read it either "
                f"({unreadable}); a statement that needs its schema will fail. "
                f"Guard: {refused}"
            )
            return
        report(
            "opened the shared database without migrating it: this worktree build "
            f"carries {len(pending)} migration(s) main does not ship "
            f"({', '.join(pending[:3])}{', …' if len(pending) > 3 else ''}), and a "
            f"statement that needs them will fail. Guard: {refused}"
        )


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session


def driver_transaction_open(connection: Connection) -> bool:
    """Whether the *DBAPI* connection — not SQLAlchemy — has a transaction open.

    The attribute is pysqlite's, and so is the problem: it is the driver
    SQLAlchemy runs in a mode where neither a SELECT nor a SAVEPOINT emits a
    `BEGIN`. This module binds SQLite for the whole process, so the assumption
    holds here by construction — and a driver without the attribute would fail
    loudly on this line rather than quietly commit the caller's Session, which
    is the right way round for a probe that `service_write` depends on.
    """
    driver: sqlite3.Connection = connection.connection.driver_connection
    return driver.in_transaction


@contextmanager
def service_write(session: Session) -> Iterator[Session]:
    """Yield the Session a service's own write should go through.

    For a service handed someone else's Session that wants its write to unwind
    independently. Two caller shapes reach such a service, and they need
    opposite things — so this decides, rather than each service deciding again.

    *A caller that has only read* — the state `get_session()` below hands every
    request — holds no transaction of its own. Writing through its Session
    means opening one, and a service may not end a transaction on a Session it
    was handed (608/610), so the lock would outlive the call. SQLite locks the
    whole *database file*, not a row, so anything slow the service does next —
    a network fetch, most of all — runs with the control plane unwritable for
    its duration, which is a lever a remote server should not have (638). We
    therefore take our own connection: the lock is acquired and released inside
    this block, the write is durable when it exits, and the caller's Session is
    left exactly as it was found.

    *A caller that is mid-write* already holds that lock because it chose to. A
    second connection would deadlock against it, so we nest inside the caller's
    transaction and let the caller own both ends — 616's contract, unchanged.
    The write becomes durable when that caller commits, and its rollback
    discards ours with its own.

    `session.in_transaction()` cannot tell the two apart: it is normally True
    by this point, autobegun by whatever the service read first, while pysqlite
    has emitted no `BEGIN`. The driver connection can, and that is what
    `driver_transaction_open` asks.

    **The yielded Session is not always the one passed in.** Resolve rows
    *through the yielded Session* — re-query rather than reusing an instance
    attached to the outer one, whose identity map the writer does not share.
    """
    if driver_transaction_open(session.connection()):
        with session.begin_nested():
            yield session
        return
    with Session(session.get_bind()) as writer, writer.begin():
        yield writer
