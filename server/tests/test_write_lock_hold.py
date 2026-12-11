"""A long hold on SQLite's write lock is logged with the code that took it.

Each test runs real transactions on a real database file, through the listeners
`session.py` arms on every engine, and reads what was logged. The threshold is
lowered rather than the tests made to sleep for ten seconds.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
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


def test_slow_work_under_this_threads_write_lock_is_refused(engine) -> None:
    with engine.connect() as conn:
        conn.execute(text("INSERT INTO t VALUES (1)"))
        with (
            mock.patch.object(write_lock_hold, "REFUSE_SLOW_WORK", True),
            pytest.raises(write_lock_hold.WriteLockHeldError, match="test_slow_work_under"),
        ):
            write_lock_hold.refuse_slow_work_under_write_lock("slow work")
        conn.commit()


def test_a_server_logs_slow_work_under_the_write_lock_and_goes_on(engine, caplog) -> None:
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with engine.connect() as conn:
        conn.execute(text("INSERT INTO t VALUES (1)"))
        with mock.patch.object(write_lock_hold, "REFUSE_SLOW_WORK", False):
            write_lock_hold.refuse_slow_work_under_write_lock("slow work")
        conn.rollback()

    assert any("slow work started while this thread holds" in m for m in _held(caplog))


@pytest.mark.parametrize("end", ["commit", "rollback", "close", "read only"])
def test_no_write_lock_is_held_once_the_transaction_ends_or_never_wrote(engine, end) -> None:
    conn = engine.connect()
    if end == "read only":
        conn.execute(text("SELECT * FROM t")).all()
    else:
        conn.execute(text("INSERT INTO t VALUES (1)"))
        assert write_lock_hold.write_lock_held_here() is not None
    if end == "commit":
        conn.commit()
    elif end == "rollback":
        conn.rollback()
    elif end == "close":
        conn.close()

    assert write_lock_hold.write_lock_held_here() is None
    with mock.patch.object(write_lock_hold, "REFUSE_SLOW_WORK", True):
        write_lock_hold.refuse_slow_work_under_write_lock("slow work")
    conn.close()


def test_another_threads_write_lock_is_not_this_threads(engine) -> None:
    """The lock another thread holds is its own to commit; this thread may do slow work."""
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with engine.connect() as conn:
            conn.execute(text("INSERT INTO t VALUES (1)"))
            holding.set()
            release.wait(5)
            conn.commit()

    other = threading.Thread(target=hold)
    other.start()
    try:
        assert holding.wait(5)
        assert write_lock_hold.write_lock_held_here() is None
    finally:
        release.set()
        other.join(5)


def test_a_connection_closed_without_an_end_event_holds_no_lock(tmp_path) -> None:
    driver = sqlite3.connect(tmp_path / "closed.db")
    driver.close()
    began = write_lock_hold.WriteBegan(at=time.monotonic(), thread="t", frames="f")
    info = {write_lock_hold._INFO_KEY: began}
    write_lock_hold._holds()[id(info)] = (driver, info, began)

    assert write_lock_hold.write_lock_held_here() is None
    assert id(info) not in write_lock_hold._holds()


def test_an_abandoned_hold_is_rolled_back_and_named(engine, tmp_path) -> None:
    """A unit of work that ends with its transaction still open gives the lock back.

    The connection is left open, as a fixture that never closes its session leaves
    it; another connection can write once the hold is released.
    """
    conn = engine.connect()
    conn.execute(text("INSERT INTO t VALUES (1)"))

    (began,) = write_lock_hold.release_abandoned_holds()

    assert "test_an_abandoned_hold_is_rolled_back_and_named" in began.frames
    assert write_lock_hold.write_lock_held_here() is None
    other = sqlite3.connect(tmp_path / "hold.db", timeout=0, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # raises "database is locked" if the hold survived
    other.execute("ROLLBACK")
    other.close()
    assert conn.execute(text("SELECT COUNT(*) FROM t")).scalar_one() == 0
    conn.close()


def test_a_committed_write_is_not_released_or_named(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO t VALUES (1)"))

    assert write_lock_hold.release_abandoned_holds() == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM t")).scalar_one() == 1
