"""Where a document's anchor set is stored (lg-code-knowledge-1189).

Two relational tables, keyed on the artifact VERSION: a document's versions are
separate `artifacts` rows (one per `ticket_id`, `kind`, `title` write), so the
version id IS `artifacts.id` and an anchoring belongs to exactly one of them.

Not a block inside the document's own `content_json` beside `delivery`. A JSON
blob cannot carry a CHECK — and "one mistyped key silently drops the entry" is
the defect this ticket is about — and it makes the anchor set unqueryable,
which leaves the operator's per-document re-anchor queue with no listing to
work from.

**`anchor_count` is a denormalised column, deliberately.** SQLite's CHECK
cannot reference another table, so the one combination the database must refuse
— state `fresh` with no anchors at all — can only be expressed against a column
on the same row. That copy is why `anchor_counts_match_their_anchor_rows` is
registered: a number maintained in two places drifts, and a drifted count is a
freshness claim made against a count nobody checked.

**`state` here is the STAMP, not the answer.** Its only readers are the
operator's re-anchor queue and the CHECK. `freshness.state_for` computes the
answer on every read and never reads this column: a stored verdict is a verdict
about a moment that has passed, which is the cached lie the ticket exists to
stop. The only writer of a `fresh` stamp is `reanchor`.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.document_anchor_enums import CitationResolution, DocumentFreshness
from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlalchemy import CheckConstraint, Index
from sqlmodel import Field, SQLModel

#: The one combination the database refuses, as SQL, named once so the model
#: and the migration cannot spell it two ways. The table is CREATEd with it:
#: SQLite does not enforce a CHECK bolted on with ALTER TABLE.
FRESH_NEEDS_AN_ANCHOR_SQL = "NOT (state = 'fresh' AND anchor_count = 0)"
FRESH_NEEDS_AN_ANCHOR = "ck_document_anchorings_fresh_needs_an_anchor"


class DocumentAnchoring(SQLModel, table=True):
    """One anchored artifact version: when it was anchored, by whom, and against what."""

    __tablename__ = "document_anchorings"
    __table_args__ = (
        # The lie, refused by the database itself rather than by the service:
        # a service can be bypassed, and a raw INSERT is how the live corpus
        # would acquire one.
        CheckConstraint(FRESH_NEEDS_AN_ANCHOR_SQL, name=FRESH_NEEDS_AN_ANCHOR),
        # One anchoring per artifact version. Without it a second row is a
        # second answer for one document and whichever the reader happens to
        # pick is the state — a non-deterministic verdict with no error.
        Index("uq_document_anchorings_artifact", "artifact_id", unique=True),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    artifact_id: str = Field(foreign_key="artifacts.id")
    anchored_at: datetime = Field(default_factory=utcnow)
    #: Who said so. A stamp with no actor is a stamp nobody owns.
    anchored_by: str = Field(default="", sa_column_kwargs={"server_default": ""})
    #: sha256 over the LF-normalised markdown body at the moment of anchoring.
    #: The WITNESS: a later re-anchor is accepted only when this differs, or a
    #: reason is recorded.
    body_hash: str = Field(default="", sa_column_kwargs={"server_default": ""})
    #: The count of this row's `document_anchors` rows, copied here because the
    #: CHECK above cannot see them. Reconciled by the registered invariant.
    anchor_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    state: DocumentFreshness = Field(
        sa_column=str_enum_column(DocumentFreshness, DocumentFreshness.UNANCHORED)
    )
    #: Free text the operator gave when the body did not change. Stored, not
    #: validated: the point is that a person said something and it is on the
    #: record, not that it matched an enum.
    #: Every column here carries a `server_default` matching the migration's own
    #: DDL. Without it a table built by `metadata.create_all` and one built by
    #: the migration answer a raw INSERT differently — one defaults the column
    #: and the other refuses it for NOT NULL — so the CHECK under test would be
    #: reached on one database and not the other, with nothing saying which.
    reanchor_reason: str = Field(default="", sa_column_kwargs={"server_default": ""})
    #: How many of this body's citations resolved to no tracked file here.
    #: Recorded rather than ignored: it is the count that blocks FRESH until a
    #: human attests the prose derives from no local source.
    foreign_citation_count: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    foreign_attested_at: datetime | None = Field(default=None)
    foreign_attested_by: str = Field(default="", sa_column_kwargs={"server_default": ""})


class DocumentAnchor(SQLModel, table=True):
    """One source file a document derives from, by CONTENT.

    No commit sha and no modification time: a commit sha invalidates on a
    commit that touched nothing this document reads, and a timestamp only tells
    you the clock moved.
    """

    __tablename__ = "document_anchors"
    __table_args__ = (Index("ix_document_anchors_anchoring", "anchoring_id"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    anchoring_id: str = Field(foreign_key="document_anchorings.id")
    #: The TRACKED repository-relative path, not the token the body wrote. A
    #: body citing `pkg/config.py` anchors `server/pkg/config.py`, or the hasher
    #: reads a path that is not there and the document reads SOURCE_GONE forever.
    path: str
    #: The git blob hash of that file's bytes: `git hash-object` agrees, so an
    #: operator can check one by hand.
    blob_hash: str
    resolution: CitationResolution = Field(
        sa_column=str_enum_column(CitationResolution, CitationResolution.EXACT)
    )
