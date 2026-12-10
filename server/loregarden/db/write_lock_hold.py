"""Name whoever holds SQLite's write lock for long.

SQLite has one write lock for the whole file. Each writer waits `busy_timeout`
(30 s, `session.py`) for it and then fails with `database is locked`. When a
burst of those failures hits, every one of them names a victim: the lease
renewal, the reconcile step, the survey loop. None names the transaction that
held the lock, and SQLite does not record a holder anywhere. A 237 s hold on
2026-12-09 starved the server, the capacity waiters and the survey loop at
once, and nothing on disk could say whose it was.

So every process that opens the database (server, CLI, `capacity run`) keeps,
per connection, when its write transaction began and the frames that began it.
When the transaction ends, by commit or rollback (closing a connection with
one open rolls it back), a hold longer than `WARN_AFTER_SECONDS` is logged with both ends. The next
burst names its holder in the log of the process that caused it.

pysqlite opens a transaction (`BEGIN`, deferred) only before a data-changing
statement; a SELECT never does (`driver_transaction_open` in `session.py`).
The first such statement is therefore where the write lock is taken, and that
is the moment recorded.

The same record answers the question before the fact. `refuse_slow_work_under_write_lock`
is called by work that can take minutes (a `git commit` runs the repository's
pre-commit hooks) and names the write transaction this thread still holds open,
which is how an 849 s hold was built: a pending edit autoflushed by a read,
then a worktree commit, then the commit of the edit (2026-12-10).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import sysconfig
import threading
import time
import traceback
from dataclasses import dataclass

from sqlalchemy import event
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

#: A hold past this is reported. Every other writer has spent this long waiting
#: by then, and at `busy_timeout` (30 s) they start failing.
WARN_AFTER_SECONDS = 10.0
#: How many of the opener's own frames to name, innermost last.
FRAMES_KEPT = 6

#: Raise, rather than log, when slow work starts under a write lock this thread
#: holds. The test suite turns it on (`tests/conftest.py`); a server keeps going
#: and logs, since the work it would refuse is slow but not wrong.
REFUSE_SLOW_WORK = False

_INFO_KEY = "loregarden_write_lock_began"
_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_LIBRARY_DIRS = tuple(
    path for path in {sysconfig.get_path("stdlib"), sysconfig.get_path("purelib")} if path
)


@dataclass(frozen=True)
class WriteBegan:
    at: float
    thread: str
    frames: str


class WriteLockHeldError(RuntimeError):
    """Slow work began while this thread held SQLite's write lock open."""


#: Per thread: the write transactions its connections hold open, keyed by
#: connection, with the driver connection that can say whether one still is and
#: the connection's record, which says whether it is still the same one.
class _ThreadHolds(threading.local):
    def __init__(self) -> None:
        super().__init__()
        self.holds: dict[int, tuple[sqlite3.Connection, dict, WriteBegan]] = {}


_THREAD_HOLDS = _ThreadHolds()


def _holds() -> dict[int, tuple[sqlite3.Connection, dict, WriteBegan]]:
    return _THREAD_HOLDS.holds


def write_lock_held_here() -> WriteBegan | None:
    """Where this thread's open write transaction began, or None when it holds none.

    Asked of the driver, not taken from the record alone: a connection
    discarded without a commit or rollback event must not read as holding.
    """
    holds = _holds()
    for key, (driver, info, began) in list(holds.items()):
        if _still_open(driver) and info.get(_INFO_KEY) is began:
            return began
        del holds[key]
    return None


def release_abandoned_holds() -> list[WriteBegan]:
    """Roll back every write transaction this thread still holds, and say where each began.

    For the end of a unit of work that owns nothing left open, a test above all:
    a session it never closed keeps its transaction, and the next work on this
    thread would be refused for a lock it never took.
    """
    released: list[WriteBegan] = []
    holds = _holds()
    for key, (driver, info, began) in list(holds.items()):
        del holds[key]
        if not _still_open(driver) or info.get(_INFO_KEY) is not began:
            continue
        driver.rollback()
        info.pop(_INFO_KEY, None)
        released.append(began)
    return released


def _still_open(driver: sqlite3.Connection) -> bool:
    try:
        return driver.in_transaction
    except sqlite3.ProgrammingError:  # silent-ok: closed, so it holds no lock
        return False


def refuse_slow_work_under_write_lock(what: str) -> None:
    """Say so when ``what``, which may take minutes, starts under this thread's write lock.

    Every other writer in every process waits behind that lock for as long as
    ``what`` runs, and fails after `busy_timeout`. The caller commits its
    pending writes first; this is the check that it did.
    """
    began = write_lock_held_here()
    if began is None:
        return
    message = (
        f"{what} started while this thread holds the database write lock "
        f"(taken at {began.frames}, {time.monotonic() - began.at:.1f}s ago); "
        "every other writer waits behind it until it ends. Commit before slow work."
    )
    if REFUSE_SLOW_WORK:
        raise WriteLockHeldError(message)
    logger.warning("%s", message)


def _own_frames() -> str:
    """The caller's frames, outside SQLAlchemy, the standard library and this module."""
    # Innermost first, and without reading source lines: this runs on every
    # write transaction in every process, so it must cost microseconds.
    frames = traceback.StackSummary.extract(
        traceback.walk_stack(sys._getframe(1)), lookup_lines=False
    )
    kept = [
        frame
        for frame in frames
        if frame.filename != __file__ and not frame.filename.startswith(_LIBRARY_DIRS)
    ][:FRAMES_KEPT]
    return (
        " <- ".join(
            f"{os.path.basename(frame.filename)}:{frame.lineno} {frame.name}" for frame in kept
        )
        or "(no frames outside libraries)"
    )


def _process() -> str:
    return f"pid {os.getpid()} {os.path.basename(sys.argv[0]) if sys.argv else ''}".rstrip()


def note_statement(info: dict, statement: str, *, in_transaction: bool) -> None:
    """Record the start of a write transaction, if this statement starts one."""
    if in_transaction or _INFO_KEY in info:
        return
    if not statement.lstrip()[:7].upper().startswith(_WRITE_VERBS):
        return
    info[_INFO_KEY] = WriteBegan(
        at=time.monotonic(), thread=threading.current_thread().name, frames=_own_frames()
    )


def note_end(info: dict, how: str) -> None:
    """Close the record of a write transaction, reporting it if it was held long."""
    began: WriteBegan | None = info.pop(_INFO_KEY, None)
    if began is None:
        return
    held = time.monotonic() - began.at
    if held < WARN_AFTER_SECONDS:
        return
    logger.warning(
        "Held the database write lock for %.1fs (%s, thread %s); every other writer "
        "waited behind it. Began at %s; ended by %s at %s",
        held,
        _process(),
        began.thread,
        began.frames,
        how,
        _own_frames(),
    )


@event.listens_for(Engine, "before_cursor_execute")
def _before_execute(conn, _cursor, statement, _parameters, _context, _executemany) -> None:
    driver = conn.connection.driver_connection
    note_statement(conn.info, statement, in_transaction=driver.in_transaction)
    began = conn.info.get(_INFO_KEY)
    if began is not None:
        _holds()[id(conn.info)] = (driver, conn.info, began)


@event.listens_for(Engine, "commit")
def _on_commit(conn) -> None:
    _holds().pop(id(conn.info), None)
    note_end(conn.info, "commit")


@event.listens_for(Engine, "rollback")
def _on_rollback(conn) -> None:
    _holds().pop(id(conn.info), None)
    note_end(conn.info, "rollback")
