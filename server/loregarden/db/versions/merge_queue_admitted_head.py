"""`merge_queue_entries.admitted_head_sha`: the PR's own head when it was admitted.

Where GitHub cannot be asked for a base's required checks (a private repository
on a free plan answers 403), the queue reads a stand-in off the PR's head. It
passed `head_sha`, which for a tree is the *local* integration tip the remote
has never seen, so GitHub answered "No commit found for SHA" and every such
entry sat on `github_unreachable` until its checks timed out
(lg-carry-product-3277, loremaker#63 and #64, holding ten done tickets off
master). Entries admitted before this column read `""` and fall back to the
PR's head as GitHub reports it now (`merge_queue_github.gating_head`).
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261212_merge_queue_admitted_head", after="20261212_delivery_recorded_by_hand")
def m_merge_queue_admitted_head(conn: Connection) -> None:
    if not table_exists(conn, "merge_queue_entries"):
        return
    add_columns_if_missing(
        conn,
        "merge_queue_entries",
        {
            "admitted_head_sha": (
                "ALTER TABLE merge_queue_entries ADD COLUMN admitted_head_sha "
                "VARCHAR NOT NULL DEFAULT ''"
            )
        },
    )
