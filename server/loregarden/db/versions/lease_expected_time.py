"""How long a claim was expected to hold its capacity, and whether anyone said so.

Additive and guarded. Null on an existing lease: nothing was stated or worked out.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261230_lease_expected_time", after="20261230_lease_time_limit_extended")
def m_lease_expected_time(conn: Connection) -> None:
    if not table_exists(conn, "docker_leases"):
        return
    add_columns_if_missing(
        conn,
        "docker_leases",
        {
            "expected_seconds": "ALTER TABLE docker_leases ADD COLUMN expected_seconds INTEGER",
            "expected_from_history": (
                "ALTER TABLE docker_leases ADD COLUMN expected_from_history "
                "BOOLEAN NOT NULL DEFAULT 0"
            ),
        },
    )
