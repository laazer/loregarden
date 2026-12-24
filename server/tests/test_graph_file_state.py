"""A graph that will not open says what the file was at that moment.

"file is not a database" failed 53 memory lookups on files that read as healthy
SQLite every time anyone looked afterwards, so the state at the failing open is
the only evidence there is.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services import graph_file_state
from loregarden.services.graph_file_state import describe_graph_file
from loregarden.services.memory_graph_connection import graph_connection


@pytest.fixture
def not_a_database(tmp_path: Path) -> Path:
    path = tmp_path / "memory.db"
    path.write_bytes(b"\x00" * 4096)
    return path


def test_a_graph_that_will_not_open_logs_and_carries_what_the_file_was(
    not_a_database: Path, caplog: pytest.LogCaptureFixture
):
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(sqlite3.DatabaseError) as raised,
        graph_connection(not_a_database, synced=True),
    ):
        pass
    [record] = [r for r in caplog.records if "would not open" in r.getMessage()]
    message = record.getMessage()
    assert str(not_a_database) in message
    assert "4096B" in message
    assert "first bytes: " + repr(b"\x00" * 16) in message
    assert any("4096B" in note for note in raised.value.__notes__)


def test_a_journal_beside_the_graph_is_named_with_its_size(not_a_database: Path):
    # Not through a failed open: SQLite deletes a journal it cannot use before
    # it reports the file, so one seen there was left after the open began.
    (not_a_database.parent / "memory.db-journal").write_bytes(b"j" * 512)
    assert "sidecars: memory.db-journal 512B" in describe_graph_file(not_a_database)


def test_an_evicted_file_is_described_without_reading_it(not_a_database: Path):
    with (
        mock.patch.object(graph_file_state, "is_evicted", return_value=True),
        mock.patch.object(Path, "open", side_effect=AssertionError("read an evicted file")),
    ):
        described = describe_graph_file(not_a_database)
    assert "evicted by iCloud" in described
    assert "first bytes: not read (evicted)" in described


def test_a_healthy_graph_opens_without_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    path = tmp_path / "memory.db"
    with caplog.at_level(logging.WARNING), graph_connection(path, synced=True) as conn:
        conn.execute("create table t (x)")
    assert not [r for r in caplog.records if "would not open" in r.getMessage()]
    assert "first bytes: the SQLite header" in describe_graph_file(path)
    assert "sidecars: none" in describe_graph_file(path)
