"""Record where five lost landings' work reached main, which nothing else can.

An audit of done tickets against `origin/main` (2026-12-15) found nine whose
landing their integration tree no longer held and whose `on_base_sha` was
empty, so `record_base_holdings` will never settle them. Every file each
readable landing added is in main's history, so each was delivered, not lost.
`loregarden_record_delivery` recorded four (lg-milestone-that-782, -916, -917,
-919). It refuses these five, so they are recorded here:

- lg-improved-memory-804 and lg-bug-hole-574: a stale
  `refs/remotes/origin/integration/*` still reaches the landing, which the
  tool's guard counted though the recorder never reads it (fixed alongside
  this, in `delivery_record._reached_by_a_ref`). 804's landing reached main in
  #412 (10 of 14 files byte-identical, the other 4 edited again before merge);
  574's in #437 and #440 (85 of 88, same reason; #440 is the later).
- lg-milestone-that-1016, lg-build-verification-521, lg-bug-hole-689: the
  landing commit is gone from the repository, so the tool cannot read it, by
  design. Delivery is read from main instead: 1016's two delegating methods are
  absent from main since #622; 521's `verified_nothing`/`ran_and_failed`
  verdicts reached main in #652; 689's spec names #322, #323 and #324 as its
  fix, #324 the last. What else a gone landing carried cannot be read.

Guarded by the record it changes: only each named ticket, only at the landing
the audit read, and only while it is still unrecorded.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: (ticket, its recorded landing, the main commit that delivered it).
DELIVERIES: tuple[tuple[str, str, str], ...] = (
    (  # #412
        "lg-improved-memory-804",
        "f432793c6f98a5b3d2308947c6933103b079243f",
        "6a60d543e74dd7860632d4950eaa795301e65173",
    ),
    (  # #440
        "lg-bug-hole-574",
        "941edd8d89d58bc729692d121c5845668a735f3f",
        "004dfeb9885229bd809399d0a7296cfd4cf20527",
    ),
    (  # #622
        "lg-milestone-that-1016",
        "7bfdaf96be5b6348e500ee5bd492cf5cfb526b25",
        "7792566d6845548f510327e846f5c54d86b48a9d",
    ),
    (  # #652
        "lg-build-verification-521",
        "ed8298906177c52a6e60595eab45e94add73b135",
        "d1d4e2b00acc5f5b16b1543be26fdd98f6d45e3a",
    ),
    (  # #324
        "lg-bug-hole-689",
        "7ad7ede0b88a1c055910902359b243071c448a69",
        "dbefb8ab04441d76e23d515da056be6a50abb902",
    ),
)


@migration("20261215_landing_deliveries_recorded", after="20261215_capacity_lease_launcher")
def m_landing_deliveries_recorded(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    if not {"external_id", "landed_sha", "on_base_sha"} <= table_columns(conn, "tickets"):
        return
    for ticket, landing, delivery in DELIVERIES:
        conn.execute(
            text(
                "UPDATE tickets SET on_base_sha = :delivery "
                "WHERE external_id = :ticket AND landed_sha = :landing AND on_base_sha = ''"
            ),
            {"delivery": delivery, "ticket": ticket, "landing": landing},
        )
