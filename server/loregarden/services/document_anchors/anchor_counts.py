"""The invariant behind the denormalised anchor count (lg-code-knowledge-1189).

SQLite's CHECK cannot reference another table, so `document_anchorings` carries
`anchor_count` as a column beside the rows it counts, and that is the only way
the database can refuse `state = 'fresh'` with no anchors at all. A number kept
in two places drifts, and a drifted count is a freshness claim made against a
count nobody checked — so the CHECK is half the fix and this is the other half.

**The repair direction matters.** The `document_anchors` rows are the fact and
the column is the copy, so the column is rewritten from the rows. A repair that
deleted anchor rows to match the column would converge just as neatly and would
destroy the anchor set.

**The repair touches the count and nothing else.** It does not tidy `state`.
Stamping a row `fresh` as part of a maintenance pass is exactly the bulk
re-anchor AC9 forbids, arriving with a reconciler's innocence.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from sqlalchemy import text
from sqlmodel import Session

_SKEWED = text(
    "SELECT n.id, n.anchor_count, COUNT(a.id) AS rows_held "
    "FROM document_anchorings n "
    "LEFT JOIN document_anchors a ON a.anchoring_id = n.id "
    "GROUP BY n.id, n.anchor_count "
    "HAVING n.anchor_count != COUNT(a.id)"
)


def skewed_anchor_counts(session: Session) -> Sequence[Violation]:
    """Anchoring rows whose `anchor_count` differs from their anchor rows."""
    return [
        Violation(
            subject_id=str(row[0]),
            ticket_id=None,
            entered_at=None,
            detail=(
                f"anchoring {row[0]} claims {row[1]} anchor(s) and holds {row[2]}; "
                "the rows are the fact and the column is the copy"
            ),
        )
        for row in session.execute(_SKEWED).all()
    ]


def rewrite_anchor_counts(session: Session, found: Sequence[Violation]) -> int:
    """Rewrite each named row's count from the rows it holds. Returns how many."""
    repaired = 0
    for violation in found:
        held = session.execute(
            text("SELECT COUNT(*) FROM document_anchors WHERE anchoring_id = :id"),
            {"id": violation.subject_id},
        ).scalar_one()
        updated = session.execute(
            text(
                "UPDATE document_anchorings SET anchor_count = :held "
                "WHERE id = :id AND anchor_count != :held"
            ),
            {"held": held, "id": violation.subject_id},
        )
        repaired += updated.rowcount or 0
    session.commit()
    return repaired


ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS = Invariant(
    name="anchor_counts_match_their_anchor_rows",
    ticket="lg-code-knowledge-1189",
    statement="every document anchoring's anchor_count equals the anchor rows it holds",
    detect=skewed_anchor_counts,
    repair=rewrite_anchor_counts,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 29),
    prevented_by=(
        "server/tests/test_document_anchors_schema.py::"
        "test_anchor_count_lives_on_the_anchoring_row_because_sqlite_cannot_look_elsewhere"
    ),
)
