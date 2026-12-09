"""Opening a memory graph's SQLite file: its journal mode, and closing it."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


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
        conn.row_factory = sqlite3.Row
        if synced:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        with conn:
            yield conn
    finally:
        conn.close()
