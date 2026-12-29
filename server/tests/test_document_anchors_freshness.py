"""R3: five states, and ZERO ANCHORS IS UNANCHORED — the class criterion (AC3).

Specification artifact 5/8 (lg-code-knowledge-1189). `freshness.state_for` is
the only predicate. It never raises, it errs stale-side, and its evaluation
order is fixed, worst first:

    1. the detector cannot run                  -> DETECTOR_UNAVAILABLE
    2. no anchoring row / anchor_count 0 /
       the stored anchor list cannot be parsed  -> UNANCHORED
    3. an anchored path is gone                  -> SOURCE_GONE
    4. an anchored path's blob hash differs      -> DRIFTED
    5. a cited path resolving to a tracked file
       absent from the stored anchor set, an
       unattested FOREIGN, or an AMBIGUOUS cite  -> UNANCHORED
    6. otherwise                                 -> FRESH

FRESH is NEVER computed as "no drifts found". Over an empty anchor list that
formulation is vacuously true, which is the reference's headline defect and the
reason this ticket exists: absence of evidence reported as positive evidence.
It is computed as anchor_count > 0 AND every anchor was read AND every anchor
matched AND every local source the body cites is in the stored anchor set AND
no citation is unresolved-and-unattested.

That fourth conjunct is a SET COMPARISON and nothing weaker stands in for it.
Re-hashing the stored anchors finds a source that MOVED; only comparing the
derived set against the stored one finds a source that was never anchored. The
count cannot do it: `anchor_counts_match_their_anchor_rows` reconciles
`anchor_count` against the anchor ROWS, so a set missing an entry whose count
was corrected to match reads as perfectly consistent.

TRAP carried from the plan and the spec: `state_for` runs inside stage-prompt
assembly for every stage of every ticket. An exception out of it is a total
outage, not a failed check, so `test_state_for_never_raises` is load-bearing.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import Artifact
from loregarden.models.domain.document_anchor_enums import AnchorDrift, DocumentFreshness
from sqlalchemy import text
from sqlmodel import Session
from tests.document_anchor_fixtures import (  # noqa: F401 - fixtures by name
    AMBIGUOUS_BODY,
    CITES_NOTHING_BODY,
    FOREIGN_BODY,
    LOCAL_ANCHORS,
    anchor_repo_fixture,
    anchor_ticket_fixture,
    fresh_document_fixture,
    local_document_fixture,
    make_document,
    reanchor_document,
    state_of,
)


def _anchoring_id(session: Session, artifact_id: str) -> str:
    row = session.execute(
        text("SELECT id FROM document_anchorings WHERE artifact_id = :artifact"),
        {"artifact": artifact_id},
    ).first()
    assert row is not None, f"no anchoring row for {artifact_id}"
    return row[0]


# ==========================================================================
# AC3 — the test the criterion names
# ==========================================================================


def test_zero_anchors_is_unanchored_not_fresh(
    db_session: Session, local_document, anchor_repo: Path
):
    """AC3, the named test. Both spellings of zero: no anchoring row at all, and
    an anchoring row whose count is zero."""
    no_row = state_of(db_session, local_document, anchor_repo)

    assert no_row.state is DocumentFreshness.UNANCHORED
    assert no_row.state is not DocumentFreshness.FRESH
    assert no_row.anchor_count == 0

    db_session.execute(
        text(
            "INSERT INTO document_anchorings "
            "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
            " foreign_citation_count) "
            "VALUES ('zero-row', :artifact, '2026-12-01T00:00:00', 'operator', 'deadbeef', 0, "
            " 'unanchored', 0)"
        ),
        {"artifact": local_document.id},
    )
    db_session.commit()

    zero_count = state_of(db_session, local_document, anchor_repo)

    assert zero_count.state is DocumentFreshness.UNANCHORED
    assert zero_count.state is not DocumentFreshness.FRESH


def test_every_zero_evidence_path_is_unanchored(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """AC3's conformance test for the CLASS. It enumerates every reachable
    zero-evidence path rather than spot-checking one, so a path nobody listed
    fails it too. None of them may report FRESH.

    The reference reaches its defect three ways — no frontmatter, an anchor
    block the parser cannot read, and one mistyped key — and this repository
    adds a fourth: a citation set that resolves to nothing at all.
    """
    paths: dict[str, Artifact] = {}

    no_row = make_document(db_session, anchor_ticket, title="no anchoring row")
    paths["no anchoring row at all"] = no_row

    counted_zero = make_document(db_session, anchor_ticket, title="count of zero")
    db_session.execute(
        text(
            "INSERT INTO document_anchorings "
            "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
            " foreign_citation_count) "
            "VALUES ('count-zero', :artifact, '2026-12-01T00:00:00', 'operator', 'beef', 0, "
            " 'unanchored', 0)"
        ),
        {"artifact": counted_zero.id},
    )
    paths["an anchoring row counting zero anchors"] = counted_zero

    unparseable = make_document(db_session, anchor_ticket, title="unparseable anchor list")
    db_session.execute(
        text(
            "INSERT INTO document_anchorings "
            "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
            " foreign_citation_count) "
            "VALUES ('unparseable', :artifact, '2026-12-01T00:00:00', 'operator', 'beef', 2, "
            " 'unanchored', 0)"
        ),
        {"artifact": unparseable.id},
    )
    db_session.execute(
        text(
            "INSERT INTO document_anchors (id, anchoring_id, path, blob_hash, resolution) "
            "VALUES ('bad-1', 'unparseable', '', '', 'exact')"
        )
    )
    paths["an anchoring row whose stored anchor list cannot be read"] = unparseable

    cites_nothing = make_document(
        db_session, anchor_ticket, title="cites nothing", body=CITES_NOTHING_BODY
    )
    paths["a body whose citation set resolves to nothing"] = cites_nothing
    db_session.commit()

    reported = {
        description: state_of(db_session, artifact, anchor_repo).state
        for description, artifact in paths.items()
    }

    assert reported == dict.fromkeys(paths, DocumentFreshness.UNANCHORED)


def test_state_for_never_raises(db_session: Session, local_document, anchor_repo: Path, tmp_path):
    """AC3. Load-bearing: this predicate runs inside stage-prompt assembly for
    every stage of every ticket, so an exception out of it is a total outage
    rather than a failed check. Every reachable failure returns a VALUE."""
    reanchor_document(db_session, local_document.id, repo_root=anchor_repo)

    missing_root = state_of(db_session, local_document, tmp_path / "not-a-checkout")
    assert isinstance(missing_root.state, DocumentFreshness)

    no_root_at_all = state_of(db_session, local_document, None)
    assert isinstance(no_root_at_all.state, DocumentFreshness)

    (anchor_repo / "pkg/widget.py").unlink()
    vanished = state_of(db_session, local_document, anchor_repo)
    assert isinstance(vanished.state, DocumentFreshness)

    db_session.execute(
        text("UPDATE document_anchors SET path = '' , blob_hash = ''"),
    )
    db_session.commit()
    unparseable = state_of(db_session, local_document, anchor_repo)
    assert isinstance(unparseable.state, DocumentFreshness)


def test_evaluation_order(db_session: Session, fresh_document, anchor_repo: Path):
    """AC3. A document that is simultaneously source-gone and drifted reports
    SOURCE_GONE: it ranks above DRIFTED because it is sticky and no re-anchor
    clears it (R11)."""
    (anchor_repo / "pkg/widget.py").unlink()
    (anchor_repo / "server/pkg/config.py").write_text(
        "PROVIDER = None  # changed\n", encoding="utf-8"
    )

    status = state_of(db_session, fresh_document, anchor_repo)

    assert status.state is DocumentFreshness.SOURCE_GONE


def test_a_detector_that_cannot_run_outranks_every_other_finding(
    db_session: Session, fresh_document, tmp_path
):
    """AC3 step 1. DETECTOR_UNAVAILABLE is first in the order: a document whose
    anchors nobody could read is not reported DRIFTED, which would be a claim
    about content nobody compared."""
    status = state_of(db_session, fresh_document, tmp_path / "gone")

    assert status.state is DocumentFreshness.DETECTOR_UNAVAILABLE


# ==========================================================================
# BREAK — the mutants the named tests above do not kill
# ==========================================================================


def test_fresh_is_not_reachable_with_a_skewed_count_and_no_anchor_rows(
    db_session: Session, local_document, anchor_repo: Path
):
    """BREAK: the vacuous formulation, reached a second way. An anchoring row can
    claim `anchor_count = 7` while holding no `document_anchors` rows — the
    denormalisation AC5's invariant exists for. Computing FRESH as "no drift
    found among the rows I read" is true over zero rows, so a count-only check
    passes `test_zero_anchors_is_unanchored_not_fresh` and still lies here."""
    db_session.execute(
        text(
            "INSERT INTO document_anchorings "
            "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
            " foreign_citation_count) "
            "VALUES ('skewed', :artifact, '2026-12-01T00:00:00', 'operator', 'beef', 7, "
            " 'fresh', 0)"
        ),
        {"artifact": local_document.id},
    )
    db_session.commit()

    assert state_of(db_session, local_document, anchor_repo).state is not DocumentFreshness.FRESH


def test_one_drifted_anchor_among_several_unchanged_is_drifted(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """BREAK: any-versus-all. An implementation asking whether the FIRST anchor
    matched, or whether ANY anchor matched, reports fresh on a document with one
    moved file — which is the whole point of a drift list."""
    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.FRESH

    (anchor_repo / "server/pkg/config.py").write_text("PROVIDER = None\n", encoding="utf-8")

    status = state_of(db_session, fresh_document, anchor_repo)

    assert status.state is DocumentFreshness.DRIFTED
    assert status.anchor_count == len(LOCAL_ANCHORS)
    drifted = {drift.path: drift.drift for drift in status.drifts}
    assert drifted == {"server/pkg/config.py": AnchorDrift.CHANGED}


def test_the_drift_list_names_only_what_actually_moved(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """BREAK: a drift list that reported every anchor, or none, would satisfy a
    test asserting only the state. The modal orders this list worst-first (D8),
    so an entry that is not really drifted sends an operator to the wrong file."""
    (anchor_repo / "pkg/widget.py").unlink()

    status = state_of(db_session, fresh_document, anchor_repo)

    assert {drift.path: drift.drift for drift in status.drifts} == {
        "pkg/widget.py": AnchorDrift.MISSING
    }


def test_state_for_reads_the_stamp_column_never(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """BREAK (X3): `document_anchorings.state` is the STAMP the CHECK constrains;
    `state_for` is the ANSWER. An implementation that returned the stored value
    would pass every test that writes through `reanchor` and would be a cached
    verdict about a moment that has passed — the lie this ticket exists to stop."""
    (anchor_repo / "server/pkg/config.py").write_text("PROVIDER = None\n", encoding="utf-8")
    db_session.execute(text("UPDATE document_anchorings SET state = 'fresh'"))
    db_session.commit()

    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.DRIFTED


def test_state_for_persists_nothing(db_session: Session, fresh_document, anchor_repo: Path):
    """BREAK: the state is recomputed on every read and persisted nowhere except
    the stamp `reanchor` writes. A predicate that wrote its verdict back would
    make the next reader trust a cache, and would write from inside stage-prompt
    assembly, which is a read path."""
    (anchor_repo / "server/pkg/config.py").write_text("PROVIDER = None\n", encoding="utf-8")
    anchoring = _anchoring_id(db_session, fresh_document.id)
    before = db_session.execute(
        text("SELECT state, anchor_count, anchored_at FROM document_anchorings WHERE id = :id"),
        {"id": anchoring},
    ).first()

    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.DRIFTED

    after = db_session.execute(
        text("SELECT state, anchor_count, anchored_at FROM document_anchorings WHERE id = :id"),
        {"id": anchoring},
    ).first()
    assert after == before


def test_two_reads_of_an_unchanged_tree_agree(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """Determinism: same input, same result, including the anchored_at it reports."""
    first = state_of(db_session, fresh_document, anchor_repo)
    second = state_of(db_session, fresh_document, anchor_repo)

    assert (first.state, first.anchor_count, first.anchored_at) == (
        second.state,
        second.anchor_count,
        second.anchored_at,
    )


def test_an_artifact_that_is_not_a_document_is_not_reported_fresh(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """Out of scope by the ticket's own list: run artifacts are not derived
    knowledge artifacts. Whatever the predicate answers for one, it is not FRESH
    — a log that reported fresh would be a freshness claim about nothing."""
    log = Artifact(
        ticket_id=anchor_ticket.id,
        # No run id: `agent_runs` is a real foreign key, so naming a run that
        # does not exist fails the INSERT and this test would fail in its own
        # setup. What makes the row not a document is its kind and its absent
        # markdown body, which is what the predicate reads.
        run_id=None,
        kind="log",
        title="Run log",
        content_json="{}",
    )
    db_session.add(log)
    db_session.commit()
    db_session.refresh(log)

    assert state_of(db_session, log, anchor_repo).state is not DocumentFreshness.FRESH


def test_a_fresh_document_really_does_report_fresh(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """The positive control. Without it, a predicate hard-wired to UNANCHORED
    passes every other assertion in this file."""
    status = state_of(db_session, fresh_document, anchor_repo)

    assert status.state is DocumentFreshness.FRESH
    assert status.anchor_count == len(LOCAL_ANCHORS)
    assert status.drifts == () or list(status.drifts) == []
    assert status.anchored_at is not None


@pytest.mark.parametrize(
    "body",
    [FOREIGN_BODY, AMBIGUOUS_BODY],
    ids=["unattested-foreign", "ambiguous"],
)
def test_an_unresolved_citation_lands_on_unanchored_and_not_a_sixth_state(
    db_session: Session, anchor_ticket, anchor_repo: Path, body: str
):
    """A4/X4: an unattested FOREIGN or AMBIGUOUS citation resolves to UNANCHORED
    — the anchor set is not established — and never to a sixth enum member."""
    document = make_document(db_session, anchor_ticket, body=body, title=f"doc {len(body)}")
    reanchor_document(db_session, document.id, repo_root=anchor_repo)

    assert state_of(db_session, document, anchor_repo).state is DocumentFreshness.UNANCHORED


def test_an_anchor_set_missing_a_cited_source_is_not_fresh_however_honest_its_count(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """AC6, in the shape no COUNT can catch and no invariant can see.

    The sibling case — a FOREIGN citation that becomes tracked — is
    `test_document_anchors_citations.py::test_a_citation_that_becomes_tracked_is_a_required_anchor`.
    This is the same root cause reached the other way, and it is deliberately
    the SAME-SIZE case: the anchor row for a cited source is replaced by a row
    for a tracked file the body never cites, and `anchor_count` still equals
    the rows it counts. Every number in the record is then consistent —
    `invariant_registry`'s `anchor_counts_match_their_anchor_rows` reads 2 == 2
    and calls it healthy — while the document derives from `pkg/widget.py` and
    nothing anchors it.

    BREAK, verified by building each one and watching this fail: (1) no
    comparison at all, which is what shipped; and (2) a comparison of
    `anchorable_citation_count` against `anchor_count`, which survives the
    citations-suite case above (there the two numbers genuinely differ, 3
    against 2) and dies here, where they are both 2. Only comparing the derived
    SET against the stored one answers "is every local source this prose
    derives from anchored".
    """
    from loregarden.services.document_anchors import hashing

    anchoring_id = _anchoring_id(db_session, fresh_document.id)
    dropped, uncited = "pkg/widget.py", "docs/notes.md"
    # The replacement carries the RIGHT hash for the file it names, so the
    # swapped row is not itself drifted: without that the document reports
    # DRIFTED, which is an earlier arm, and the deficient set goes untested.
    db_session.execute(
        text(
            "UPDATE document_anchors SET path = :uncited, blob_hash = :hash "
            "WHERE anchoring_id = :a AND path = :p"
        ),
        {
            "a": anchoring_id,
            "p": dropped,
            "uncited": uncited,
            "hash": hashing.blob_hash((anchor_repo / uncited).read_bytes()),
        },
    )
    db_session.commit()

    status = state_of(db_session, fresh_document, anchor_repo)

    # Nothing in the record disagrees with anything else in the record.
    assert status.anchor_count == len(LOCAL_ANCHORS)
    assert status.anchorable_citation_count == len(LOCAL_ANCHORS)
    assert status.drifts == () or list(status.drifts) == []
    # And the set is still missing the source the prose calls load-bearing.
    assert status.state is DocumentFreshness.UNANCHORED
    assert dropped in status.reason
