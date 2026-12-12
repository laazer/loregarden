"""Record the two deliveries whose commits predate the `Ticket:` trailer.

`deliveries_outside_the_pipeline_are_recorded` (lg-carry-product-3276) reads
``Ticket: <external id>`` off the base's log, which is how every PR body here
has named its ticket since around 2026-10. Two tickets in the TinkerCG
initiative's done ledger were delivered before that, so no line names them, and
the invariant leaves them reading "done, no landing recorded" forever.

Both were verified on 2026-12-12 by reading the base, not by trusting a record:

- `lg-carry-product-818` (documents on any ticket, and a way to read artifacts
  back): its own description names the squash, `60350395` (#435), and
  `git merge-base --is-ancestor` puts it on loregarden's `origin/main`.
- `lmkr-execution-leaves-97` (land_verify.sh and pytest_by_id.sh, which
  loremaker did not have): both files are present at `origin/master`, added by
  `24d3de01` (#60).

Guarded by the record it changes: only those two tickets, and only while each
still reads as having no landing at all. Writes `on_base_sha` alone, as
`delivered_by_trailer` does: a `landed_sha` is a landing loregarden ran, which
`land_verification_ran` would report for a receipt these cannot have.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: External id → the delivering commit on its base.
_DELIVERED = {
    "lg-carry-product-818": "603503958901f885e200c954e425c3d2a990f872",
    "lmkr-execution-leaves-97": "24d3de01c6535ab58019538fbf97f7f6cc41722e",
}


@migration("20261212_delivery_recorded_by_hand", after="20261212_initiative_drive")
def m_delivery_recorded_by_hand(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    columns = table_columns(conn, "tickets")
    if not {"external_id", "landed_sha", "on_base_sha"} <= columns:
        return
    for external_id, commit in _DELIVERED.items():
        conn.execute(
            text(
                "UPDATE tickets SET on_base_sha = :commit "
                "WHERE external_id = :external_id AND landed_sha = '' AND on_base_sha = ''"
            ),
            {"commit": commit, "external_id": external_id},
        )
