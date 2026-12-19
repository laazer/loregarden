"""`docker_capacity_pool.host_load_per_cpu`: the load average per cpu, beside `external_cpus`.

Measured with the host ceiling and read by `docker_ledger.load_patience_seconds`,
which scales how long outside load holds a heavy claim back. Additive and
guarded: an existing row reads 0, "not measured", which leaves the patience at
its base until the next measurement writes a real figure.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261214_capacity_host_load_per_cpu", after="20261212_ticket_source_ref")
def m_capacity_host_load_per_cpu(conn: Connection) -> None:
    if not table_exists(conn, "docker_capacity_pool"):
        return
    add_columns_if_missing(
        conn,
        "docker_capacity_pool",
        {
            "host_load_per_cpu": (
                "ALTER TABLE docker_capacity_pool ADD COLUMN host_load_per_cpu REAL NOT NULL DEFAULT 0"
            )
        },
    )
