"""When a held command's time limit was extended because it was still making progress.

Additive and guarded. Null on an existing lease: nothing extended it.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261230_lease_time_limit_extended", after="20261230_static_qa_into_architecture")
def m_lease_time_limit_extended(conn: Connection) -> None:
    if not table_exists(conn, "docker_leases"):
        return
    add_columns_if_missing(
        conn,
        "docker_leases",
        {
            "time_limit_extended_at": (
                "ALTER TABLE docker_leases ADD COLUMN time_limit_extended_at DATETIME"
            ),
        },
    )
