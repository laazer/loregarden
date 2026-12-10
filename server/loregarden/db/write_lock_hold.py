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
"""

from __future__ import annotations

import logging
import os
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


@event.listens_for(Engine, "commit")
def _on_commit(conn) -> None:
    note_end(conn.info, "commit")


@event.listens_for(Engine, "rollback")
def _on_rollback(conn) -> None:
    note_end(conn.info, "rollback")
