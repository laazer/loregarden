"""Two columns the symbol map's staleness rules need (lg-code-knowledge-1149).

- `symbol_map_checkout_files.semantic_content_id`: nullable, no default, no
  foreign key. The second per-pass watermark over the one content hash. No
  foreign key on purpose: `contents.drop_unreferenced` deletes a content the
  instant its last file row stops naming it, and a watermark naming a dropped
  content is precisely the stale answer the column exists to keep readable —
  a reference would either block that sweep or null the watermark out from
  under its reader. No default, because absent and empty are different misses
  and a default would collapse them.
- `symbol_map_partitions.index_generation`: NOT NULL defaulting to `""`.

**No backfill, deliberately.** `""` differs from every generation constant, so
every partition written before this migration reads as unusable and is rebuilt
on its next refresh. Stamping the current generation onto rows nobody re-read
would be the laundering the generation exists to prevent, and it is the tidy
edit a later reader will be tempted by — this paragraph is why it is wrong.

Each statement guards itself, so a second run changes nothing.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

#: Spelled again here: the shared-database guard reads ids from source literals.
MIGRATION_ID = "20261229_symbol_map_watermarks"


@migration("20261229_symbol_map_watermarks", after="20261228_blobert_playthrough_stage")
def m_symbol_map_watermarks(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "symbol_map_checkout_files",
        {
            "semantic_content_id": (
                "ALTER TABLE symbol_map_checkout_files ADD COLUMN semantic_content_id VARCHAR"
            )
        },
    )
    add_columns_if_missing(
        conn,
        "symbol_map_partitions",
        {
            "index_generation": (
                "ALTER TABLE symbol_map_partitions "
                "ADD COLUMN index_generation VARCHAR NOT NULL DEFAULT ''"
            )
        },
    )


# A backfill added here later would be an `UPDATE … SET semantic_content_id`,
# which `test_symbol_map_watermarks.py::`
# `test_no_code_path_in_the_package_writes_the_semantic_watermark` reads as a
# producer and refuses. That is deliberate: this file gets no exemption, so
# the paragraph above is enforced rather than merely argued.
