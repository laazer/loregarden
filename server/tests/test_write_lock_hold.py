"""A long hold on SQLite's write lock is logged with the code that took it.

Each test runs real transactions on a real database file, through the listeners
`session.py` arms on every engine, and reads what was logged. The threshold is
lowered rather than the tests made to sleep for ten seconds.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from unittest import mock

import pytest
from loregarden.db import (
    session as _armed,  # noqa: F401  (arms the listeners, as every process does)
)
from loregarden.db import write_lock_hold
from sqlalchemy import create_engine, text

HOLD = 0.3
LOGGER = write_lock_hold.__name__


@pytest.fixture(name="engine")
def engine_fixture(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'hold.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (n INTEGER)"))
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def _low_threshold():
    with mock.patch.object(write_lock_hold, "WARN_AFTER_SECONDS", HOLD / 2):
        yield


def _held(caplog) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == LOGGER and r.levelno == logging.WARNING
    ]


def _write_and_hold(engine, end: str) -> None:
    conn = engine.connect()
    conn.execute(text("INSERT INTO t VALUES (1)"))
    time.sleep(HOLD)
    if end == "commit":
        conn.commit()
    elif end == "rollback":
        conn.rollback()
    conn.close()


@pytest.mark.parametrize("end", ["commit", "rollback", "close"])
def test_a_long_write_is_reported_naming_who_took_the_lock(engine, caplog, end) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    _write_and_hold(engine, end)

    (message,) = _held(caplog)
    assert "_write_and_hold" in message.split("; ended by")[0], message
    assert "Held the database write lock for" in message


def test_the_lock_really_is_held_for_the_span_reported(engine, tmp_path, caplog) -> None:
    """The recorded start is when the write lock is taken, not some earlier read."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    conn = engine.connect()
    conn.execute(text("SELECT * FROM t")).all()
    other = sqlite3.connect(tmp_path / "hold.db", timeout=0, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # a read took no lock: another writer still can
    other.execute("ROLLBACK")
    conn.execute(text("INSERT INTO t VALUES (1)"))
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        other.execute("BEGIN IMMEDIATE")
    time.sleep(HOLD)
    conn.commit()
    conn.close()
    other.close()

    assert len(_held(caplog)) == 1


def test_a_quick_write_is_not_reported(engine, caplog) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO t VALUES (1)"))

    assert _held(caplog) == []


def test_a_long_read_takes_no_write_lock_and_is_not_reported(engine, caplog) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with engine.connect() as conn:
        conn.execute(text("SELECT * FROM t")).all()
        time.sleep(HOLD)
        conn.commit()

    assert _held(caplog) == []


def test_each_transaction_is_timed_from_its_own_first_write(engine, caplog) -> None:
    """A connection reused from the pool starts each transaction's clock afresh."""
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with engine.connect() as conn:
        conn.execute(text("INSERT INTO t VALUES (1)"))
        conn.commit()
        time.sleep(HOLD)  # idle between transactions: no lock held
        conn.execute(text("INSERT INTO t VALUES (2)"))
        conn.commit()

    assert _held(caplog) == []
