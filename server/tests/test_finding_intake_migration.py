"""`20261217_finding_intake` brings a live database's discovery rows up to the filing check.

The live `ticket_discoveries` predates the three columns `finding_intake` writes,
and `create_all` adds tables but never columns, so the migration adds them.
"""

from __future__ import annotations

from loregarden.db.migration_utils import (
    drop_columns_if_present,
    index_exists,
    table_columns,
    table_exists,
)
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions.finding_intake import m_finding_intake
from sqlalchemy import create_engine, text
from sqlmodel import SQLModel

NEW_COLUMNS = {"own_work_paths_json", "distinct_from_json", "distinct_reason"}


def _old_shape():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        drop_columns_if_present(conn, "ticket_discoveries", sorted(NEW_COLUMNS))
        conn.execute(text("DROP TABLE finding_occurrences"))
    return engine


def test_it_is_registered():
    assert "20261217_finding_intake" in {mid for mid, _ in MIGRATIONS}


def test_it_adds_the_columns_and_the_table_and_reruns_as_a_no_op():
    engine = _old_shape()
    with engine.begin() as conn:
        assert not NEW_COLUMNS & table_columns(conn, "ticket_discoveries")
        m_finding_intake(conn)
        m_finding_intake(conn)

        assert NEW_COLUMNS <= table_columns(conn, "ticket_discoveries")
        assert table_exists(conn, "finding_occurrences")
        assert index_exists(conn, "ix_finding_occurrences_ticket_id")
        defaults = {
            row[1]: row[4] for row in conn.execute(text("PRAGMA table_info(ticket_discoveries)"))
        }
    assert defaults["own_work_paths_json"] == "'[]'"
    assert defaults["distinct_from_json"] == "'[]'"
    assert defaults["distinct_reason"] == "''"
