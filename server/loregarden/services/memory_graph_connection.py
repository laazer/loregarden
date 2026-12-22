"""Opening a memory graph's SQLite file: its journal mode, and closing it."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from loregarden.services.graph_file_state import describe_graph_file

logger = logging.getLogger(__name__)


@contextmanager
def graph_connection(db_path: Path, *, synced: bool) -> Iterator[sqlite3.Connection]:
    """A configured connection, committed on success, rolled back on error,
    and always closed.

    `with sqlite3.connect(...)` alone commits but never closes, and a
    connection holds itself through its statement cache, so only the cyclic
    garbage collector frees it. Its WAL was then checkpointed into the file
    whenever the collector happened to run, and every open graph held file
    handles until then.

    `synced` is a file under iCloud: there a WAL beside the file syncs apart
    from it, so the journal is DELETE with full syncs.
    """
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        try:
            _configure(conn, synced=synced)
        except sqlite3.DatabaseError as exc:
            # The first statement is the first read of the file, so this is
            # where "file is not a database" surfaces. Say what the file was
            # right then; afterwards it has always looked healthy.
            state = describe_graph_file(db_path)
            exc.add_note(f"the graph file when it would not open: {state}")
            logger.warning("Memory graph %s would not open (%s); the file: %s", db_path, exc, state)
            raise
        with conn:
            yield conn
    finally:
        conn.close()


def _configure(conn: sqlite3.Connection, *, synced: bool) -> None:
    conn.row_factory = sqlite3.Row
    if synced:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=FULL")
    else:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
