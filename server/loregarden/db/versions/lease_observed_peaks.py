"""A lease records the highest memory any one sample of its tree read.

`DockerLease` already said how a held command ENDED — its exit status, and the
host's free memory and load as it died — and nothing about how much it used
while it ran. So the ledger could refuse a grant and never say whether the
grant was the right size.

`capacity_activity` already walks the held command's process tree with `ps`
once a minute for CPU. Summing RSS over the same walk costs nothing more: one
`ps`, one write, four columns.

The columns say `observed_peak` and not `peak`, which is the whole point. The
interval is 60 seconds, so a browser peaking between two readings is not
measured and the stored number is below the true peak by an unknown amount. It
is recorded with its interval and its reading count so it can be read as a peak
over something in particular. The disk column stays null from this sampler: `ps`
reports no disk figure at all, and a fabricated one would be exactly the
estimate-presented-as-a-bound this ledger exists to avoid.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again in the decorator: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261203_lease_observed_peaks"


@migration("20261203_lease_observed_peaks", after="20261202_planner_expands_initiative")
def m_lease_observed_peaks(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "docker_leases",
        {
            "observed_peak_memory_mb": (
                "ALTER TABLE docker_leases ADD COLUMN observed_peak_memory_mb INTEGER"
            ),
            "observed_peak_disk_mb": (
                "ALTER TABLE docker_leases ADD COLUMN observed_peak_disk_mb INTEGER"
            ),
            "observed_peak_sample_interval_seconds": (
                "ALTER TABLE docker_leases ADD COLUMN observed_peak_sample_interval_seconds FLOAT"
            ),
            "observed_peak_sample_count": (
                "ALTER TABLE docker_leases ADD COLUMN "
                "observed_peak_sample_count INTEGER NOT NULL DEFAULT 0"
            ),
        },
    )
