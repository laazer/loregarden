"""The migration that drops the removed features' tables destroys no row."""

from __future__ import annotations

import logging

import pytest
from loregarden.db.migration_utils import table_exists
from loregarden.db.versions.drop_dead_feature_tables import (
    DEAD_TABLES,
    m_drop_dead_feature_tables,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


@pytest.fixture
def engine() -> Engine:
    """Each dead table as it stands on a database that predates the removal."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        for table in DEAD_TABLES:
            conn.execute(text(f'CREATE TABLE "{table}" (id VARCHAR PRIMARY KEY)'))
    return engine


def test_every_empty_dead_table_is_dropped(engine: Engine):
    with engine.begin() as conn:
        m_drop_dead_feature_tables(conn)
        assert [t for t in DEAD_TABLES if table_exists(conn, t)] == []


def test_a_table_holding_rows_is_kept_and_named(engine: Engine, caplog):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO queue_snapshots (id) VALUES ('s1')"))
        with caplog.at_level(logging.WARNING):
            m_drop_dead_feature_tables(conn)
        kept = [t for t in DEAD_TABLES if table_exists(conn, t)]
        assert kept == ["queue_snapshots"]
        assert conn.execute(text("SELECT id FROM queue_snapshots")).scalars().all() == ["s1"]
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "queue_snapshots" in caplog.records[0].getMessage()


def test_running_it_again_changes_nothing(engine: Engine):
    with engine.begin() as conn:
        m_drop_dead_feature_tables(conn)
        m_drop_dead_feature_tables(conn)
        assert [t for t in DEAD_TABLES if table_exists(conn, t)] == []


def test_a_database_that_never_had_them_is_untouched():
    with create_engine("sqlite://").begin() as conn:
        m_drop_dead_feature_tables(conn)
        assert [t for t in DEAD_TABLES if table_exists(conn, t)] == []
