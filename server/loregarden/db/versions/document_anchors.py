"""Document anchorings and their anchors (lg-code-knowledge-1189).

See `models.domain.document_anchor_tables`. Both tables start empty, and that
is deliberate: a document with no anchoring row is already UNANCHORED by the
evaluation order, so a retrofit row would be a second spelling of the same fact
and a second thing to keep true.

The CHECK is the point of this migration and not decoration. The table is
CREATEd carrying it, because SQLite does not enforce a CHECK bolted on with
ALTER TABLE without a full table rebuild — a migration that created the table
plain and added the constraint afterwards would ship it disabled while the
model's own `__table_args__` still looked right, and the only test that could
tell is one that applies the migration rather than `metadata.create_all`.

Each statement guards itself, so this is a no-op on a database that already has
the tables and completes a partial build rather than failing.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from loregarden.models.domain.document_anchor_tables import (
    FRESH_NEEDS_AN_ANCHOR,
    FRESH_NEEDS_AN_ANCHOR_SQL,
)
from sqlalchemy import Connection, text

_ANCHORINGS = (
    "CREATE TABLE document_anchorings ("
    "id VARCHAR NOT NULL PRIMARY KEY, "
    "artifact_id VARCHAR NOT NULL REFERENCES artifacts(id), "
    "anchored_at DATETIME NOT NULL, "
    "anchored_by VARCHAR NOT NULL DEFAULT '', "
    "body_hash VARCHAR NOT NULL DEFAULT '', "
    "anchor_count INTEGER NOT NULL DEFAULT 0, "
    "state VARCHAR NOT NULL, "
    "reanchor_reason VARCHAR NOT NULL DEFAULT '', "
    "foreign_citation_count INTEGER NOT NULL DEFAULT 0, "
    "foreign_attested_at DATETIME, "
    "foreign_attested_by VARCHAR NOT NULL DEFAULT '', "
    # Named and spelled from the model, so the two cannot disagree.
    f"CONSTRAINT {FRESH_NEEDS_AN_ANCHOR} CHECK ({FRESH_NEEDS_AN_ANCHOR_SQL})"
    ")"
)

_ANCHORS = (
    "CREATE TABLE document_anchors ("
    "id VARCHAR NOT NULL PRIMARY KEY, "
    "anchoring_id VARCHAR NOT NULL REFERENCES document_anchorings(id), "
    "path VARCHAR NOT NULL, "
    "blob_hash VARCHAR NOT NULL, "
    "resolution VARCHAR NOT NULL"
    ")"
)

_INDEXES = {
    # One anchoring per artifact version: a second row is a second answer for
    # one document, and whichever the reader picks is the state.
    "uq_document_anchorings_artifact": (
        "CREATE UNIQUE INDEX uq_document_anchorings_artifact ON document_anchorings (artifact_id)"
    ),
    "ix_document_anchors_anchoring": (
        "CREATE INDEX ix_document_anchors_anchoring ON document_anchors (anchoring_id)"
    ),
}


@migration("20261229_document_anchors", after="20261229_symbol_map_watermarks")
def m_document_anchors(conn: Connection) -> None:
    if not table_exists(conn, "document_anchorings"):
        conn.execute(text(_ANCHORINGS))
    if not table_exists(conn, "document_anchors"):
        conn.execute(text(_ANCHORS))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
