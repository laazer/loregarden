"""How long a lease held by in-server work may go unrenewed.

A land verification runs inside the uvicorn process, and its lease stamps
`holder_pid` with `os.getpid()` — the server's. `holder_gone` is therefore
permanently false for it, and when the work ended without releasing, the grant
sat `held` until the TTL 30 minutes later with the next publish queued behind
nothing (lg-carry-product-3343).

Additive and nullable, so it is safe on a database holding live leases. A row
written before this reads back as "no heartbeat promised", which the reaper and
the invariant both treat as "not judged by the renew" rather than as "stale".
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261215_capacity_in_server_heartbeat", after="20261215_capacity_lease_launcher")
def m_capacity_in_server_heartbeat(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "docker_leases",
        {
            "heartbeat_bound_seconds": (
                "ALTER TABLE docker_leases ADD COLUMN heartbeat_bound_seconds INTEGER"
            )
        },
    )
