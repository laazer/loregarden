"""Build each test's starting database once per process, and copy it per test.

Two templates, for the two fixtures that used to build from scratch every time.

**The schema**, for ``isolated_db``, which every test uses: ``create_all`` cost
~0.15s per test, ~16 CPU-minutes a run, to produce the same empty schema six
thousand times.

**The seeded database and workspace repo**, for tests that request ``client``.
That fixture used to seed, ``git init`` a throwaway repo (five subprocesses),
then start the app, whose lifespan re-ran every migration against a schema with
no ledger (so every guard ran) and seeded a second time — about 3s per test
before the test ran a line, across roughly 780 tests.

Both are copied by ``isolated_db`` before its engine opens. That placement is
the point: a test's own fixtures write into ``isolated_db`` before ``client``
is set up (the docker-capacity tests pin a ceiling that way), so restoring any
later would silently erase them.

A file copy where the source has nothing pending beside it, else the SQLite
backup API, which is consistent even with WAL frames not yet checkpointed.
"""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DatabaseError
from sqlmodel import SQLModel, create_engine
from tests.repo_templates import copy_repo


@dataclass(frozen=True)
class SeededTemplate:
    """A seeded, migrated database whose workspace points at ``repo``."""

    database: Path
    repo: Path

    def copy_repo(self, destination: Path) -> Path:
        """A private copy of the workspace repo for one test."""
        copy_repo(self.repo, destination)
        return destination


def build_schema_template(path: Path) -> Path:
    """Write an empty database holding every table in ``SQLModel.metadata``.

    Built after collection, so every model module the suite imports has
    registered its tables. Nothing in the suite defines a table of its own.
    """
    engine = create_engine(f"sqlite:///{path}")
    try:
        SQLModel.metadata.create_all(engine)
    finally:
        engine.dispose()
    return path


#: Files beside a database that hold writes its main file does not have yet.
_PENDING_WRITE_SUFFIXES = ("-wal", "-journal")


def copy_database(source: Path, destination: Path) -> None:
    """Copy one SQLite database to a path no engine has opened yet.

    A file copy when nothing is pending beside the source: the main file is then
    the whole database, and copying it is ~1ms against ~7ms for the backup API,
    paid by every test. With a WAL or rollback journal beside it (a database
    something still has open), the backup API, which reads through it.
    """
    if not any(source.with_name(source.name + s).exists() for s in _PENDING_WRITE_SUFFIXES):
        shutil.copyfile(source, destination)
        return
    src = sqlite3.connect(source)
    try:
        dst = sqlite3.connect(destination)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def without_fsync(engine: Engine) -> None:
    """Every connection ``engine`` opens commits without waiting on the disk.

    A test's database outlives nothing: a crash fails the test whether or not
    its last commit reached the platter. Visibility does not change, since other
    connections and processes read the OS's pages either way, only how long a
    commit waits (an fsync of the WAL per commit, at SQLite's default).
    """
    event.listen(engine, "connect", _synchronous_off)


def _synchronous_off(dbapi_connection, _record) -> None:
    dbapi_connection.execute("PRAGMA synchronous=OFF")


class DatabaseCopyUnavailable(RuntimeError):
    """A test's own database copy could not be opened; says what SQLite said and where."""


def open_wal(engine: Engine, database: Path) -> None:
    """Open ``engine`` once and put ``database`` in WAL mode, or say exactly why not.

    SQLite's "disk I/O error" names a family, not a cause: on 2026-12-11
    registry-checks failed 38 tests with it, and the extended code that would
    have told a full volume (`SQLITE_IOERR_SHMSIZE`) from anything else, and
    how much room the volume had, were both gone with the run. They go into the
    error now.
    """
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    except DatabaseError as exc:
        code = getattr(exc.orig, "sqlite_errorname", "") or "no extended code"
        try:
            usage = shutil.disk_usage(database.parent)
            room = f"{usage.free / 2**20:.1f} MiB free of {usage.total / 2**20:.0f} MiB"
        except OSError as disk_exc:
            room = f"free space unreadable: {disk_exc}"
        raise DatabaseCopyUnavailable(
            f"cannot open the test database {database}: {exc.orig} ({code}); "
            f"{database.parent}: {room}"
        ) from exc
