"""What a tree publish read on the publish ref before it cut, and what it cut.

The two values `superseded_publish_invariant` compares the publish ref against
(lg-milestone-that-3350).

`leased_publish_sha` is NULLABLE on purpose, and NULL is its default: NULL is
"the read failed, or has not happened", which is not the same answer as `""`
("the ref is genuinely absent"), and the detector concludes nothing from the
first and compares the second. A row written by an older build reads NULL, which
is exactly right — it read nothing. Nothing to backfill.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261219_tree_publish_claim_lease", after="20261217_tree_publish_claims")
def m_tree_publish_claim_lease(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tree_publish_claims",
        {
            "leased_publish_sha": (
                "ALTER TABLE tree_publish_claims ADD COLUMN leased_publish_sha VARCHAR"
            ),
            "cut_sha": (
                "ALTER TABLE tree_publish_claims ADD COLUMN cut_sha VARCHAR NOT NULL DEFAULT ''"
            ),
        },
    )
