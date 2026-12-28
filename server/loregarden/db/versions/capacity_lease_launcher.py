"""The launching command behind a capacity lease, as a pid.

A waiter's `holder_pid` is the `loregarden capacity run` python that asked, and
it answers only "is the asker still there". On 2026-12-14 three WAITING leases
answered yes while being worth nothing: each sat inside a pre-push hook whose
`git push` had been killed, polling faithfully at the head of a strict
head-of-line queue for a grant no command would consume (lg-carry-product-3338).

Additive and nullable, so it is safe on a database holding live leases. A row
written before this reads back as "no launcher recorded", which the reaper and
the invariant both treat as "not judged by this" rather than as "gone".
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261215_capacity_lease_launcher", after="20261214_capacity_agent_overuse")
def m_capacity_lease_launcher(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "docker_leases",
        {"launcher_pid": "ALTER TABLE docker_leases ADD COLUMN launcher_pid INTEGER"},
    )
