"""`docker_leases.observed_cpus` and `docker_capacity_pool.overuse_cpus`.

What an agent run's process tree was measured using, and the pool's sum of what
held agent runs used beyond their bookings (`services/capacity/agent_overuse`).
Additive and guarded: existing rows read 0, "not measured", which holds nothing
back until the first sample writes a real figure.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261214_capacity_agent_overuse", after="20261214_capacity_host_load_per_cpu")
def m_capacity_agent_overuse(conn: Connection) -> None:
    if table_exists(conn, "docker_leases"):
        add_columns_if_missing(
            conn,
            "docker_leases",
            {
                "observed_cpus": (
                    "ALTER TABLE docker_leases ADD COLUMN observed_cpus REAL NOT NULL DEFAULT 0"
                )
            },
        )
    if table_exists(conn, "docker_capacity_pool"):
        add_columns_if_missing(
            conn,
            "docker_capacity_pool",
            {
                "overuse_cpus": (
                    "ALTER TABLE docker_capacity_pool ADD COLUMN overuse_cpus REAL NOT NULL DEFAULT 0"
                )
            },
        )
