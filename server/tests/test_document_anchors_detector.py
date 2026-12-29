"""R10: a detector that cannot run says so, and only a run clears it.

Specification artifact 8/8 (lg-code-knowledge-1189). Defect 5 of the surveyed
reference is that a deleted file and an unavailable git produced byte-identical
output and the error was discarded. Here they are different states and the
reason is CARRIED: DRIFTED (the content moved), SOURCE_GONE (the file is gone),
DETECTOR_UNAVAILABLE (nobody could look), each with the detector's own words in
`AnchorStatus.reason`.

DETECTOR_UNAVAILABLE is clearable only by a successful detector run — never by a
timeout, a sweep, or the passage of time. A11: that holds structurally, because
the state is computed and never stored, so there is nothing to clear. What the
tests here pin is the other half — that no sweep can write a row to `fresh`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain.document_anchor_enums import DocumentFreshness
from loregarden.services.document_anchors import freshness
from loregarden.services.invariant_registry import INVARIANTS
from sqlalchemy import text
from sqlmodel import Session
from tests.document_anchor_fixtures import (  # noqa: F401 - fixtures by name
    anchor_repo_fixture,
    anchor_ticket_fixture,
    fresh_document_fixture,
    local_document_fixture,
    state_of,
)


def test_a_vanished_file_and_an_unreadable_detector_are_different_states(
    db_session: Session, fresh_document, anchor_repo: Path, tmp_path
):
    """AC10, the named test. The reference folded these two into one output; the
    two words on screen (`Source gone`, `Cannot check`) are the fix, and they
    carry different reasons because the remedies differ — editing the document
    against running the detector somewhere it can run."""
    (anchor_repo / "pkg/widget.py").unlink()
    gone = state_of(db_session, fresh_document, anchor_repo)

    unavailable = state_of(db_session, fresh_document, tmp_path / "no-such-checkout")

    assert gone.state is DocumentFreshness.SOURCE_GONE
    assert unavailable.state is DocumentFreshness.DETECTOR_UNAVAILABLE
    assert gone.reason and unavailable.reason
    assert gone.reason != unavailable.reason


def test_the_reason_carries_the_detectors_own_words(
    db_session: Session, fresh_document, anchor_repo: Path, monkeypatch
):
    """AC10, the named test. The reference discarded the error. An OSError's own
    message reaches `reason` rather than being replaced by a generic sentence,
    following `symbol_map/freshness.py`, which widened its reader to carry the
    tool's words rather than re-running the command to capture stderr."""
    message = "Input/output error reading the object store"

    def explode(*_args, **_kwargs):
        raise OSError(message)

    monkeypatch.setattr(
        "loregarden.services.document_anchors.hashing.blob_hash", explode, raising=True
    )

    status = state_of(db_session, fresh_document, anchor_repo)

    assert status.state is DocumentFreshness.DETECTOR_UNAVAILABLE
    assert message in status.reason


def test_a_vanished_file_names_the_path_in_its_reason(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """BREAK: `reason` must be the detector's finding, not a constant. A fixed
    sentence per state satisfies "the reasons differ" and tells the operator
    nothing — and the modal's refusal copy names the vanished file by path."""
    (anchor_repo / "pkg/widget.py").unlink()

    assert "pkg/widget.py" in state_of(db_session, fresh_document, anchor_repo).reason


def test_a_detector_that_could_not_run_logs_at_warning(
    db_session: Session, fresh_document, tmp_path, caplog
):
    """AC10 constraint. Not debug, not info — those are below the default handler
    level, so a detector that quietly stopped looking would leave no trace at all
    in a live run's log."""
    with caplog.at_level("WARNING"):
        status = state_of(db_session, fresh_document, tmp_path / "gone")

    assert status.state is DocumentFreshness.DETECTOR_UNAVAILABLE
    assert any(record.levelname in ("WARNING", "ERROR") for record in caplog.records), (
        "a detector that could not run left nothing in the log at or above WARNING"
    )


def test_a_programming_error_is_not_swallowed_as_detector_unavailable(
    db_session: Session, fresh_document, anchor_repo: Path, monkeypatch
):
    """BREAK, and the counterweight to `test_state_for_never_raises`.

    The cheap way to guarantee never-raises is `except Exception`, which buries a
    TypeError in the comparison as DETECTOR_UNAVAILABLE forever: every document
    reads `Cannot check`, nothing is ever wrong, and no test fails. The catch
    names OSError and the parse errors. The two tests are in deliberate tension
    and both are the contract: expected failures return a value, bugs surface.
    """

    def explode(*_args, **_kwargs):
        raise TypeError("blob_hash() got a str where it wanted bytes")

    monkeypatch.setattr(
        "loregarden.services.document_anchors.hashing.blob_hash", explode, raising=True
    )

    with pytest.raises(TypeError):
        state_of(db_session, fresh_document, anchor_repo)


# ==========================================================================
# Nothing clears it but a run
# ==========================================================================


def test_detector_unavailable_is_never_written_to_the_stamp_column(
    db_session: Session, fresh_document, tmp_path
):
    """AC10 constraint. The stamp is written only by `reanchor`. A state_for call
    that could not look must leave the row exactly as it found it, or an outage
    would rewrite the operator's re-anchor queue."""
    before = db_session.execute(text("SELECT state FROM document_anchorings")).scalar_one()

    state_of(db_session, fresh_document, tmp_path / "gone")

    after = db_session.execute(text("SELECT state FROM document_anchorings")).scalar_one()
    assert after == before
    assert after != DocumentFreshness.DETECTOR_UNAVAILABLE.value


def test_detector_unavailable_is_not_cleared_by_a_sweep(db_session: Session, fresh_document):
    """AC10, the named test. No registered invariant repair may set an anchoring
    row to `fresh`: a sweep that did would be exactly the mass re-anchor AC9
    forbids, arriving as a maintenance task.

    Only the invariants that read these rows are run — the whole registry is
    around a hundred detectors and this test has a per-test ceiling to keep.
    """
    db_session.execute(
        text("UPDATE document_anchorings SET state = :state"),
        {"state": DocumentFreshness.DRIFTED.value},
    )
    db_session.commit()

    touching = [
        invariant
        for invariant in INVARIANTS
        if "anchor" in invariant.name or "document" in invariant.name
    ]
    assert touching, "this ticket registers at least one invariant over these rows"
    for invariant in touching:
        found = invariant.detect(db_session)
        if invariant.repair is not None and found:
            invariant.repair(db_session, found)

    assert (
        db_session.execute(text("SELECT state FROM document_anchorings")).scalar_one()
        == DocumentFreshness.DRIFTED.value
    )


def test_only_reanchor_writes_a_fresh_stamp():
    """AC10 constraint, enumerated rather than spot-checked: the package is
    searched for every write of the FRESH value, and only the writer may hold one.

    A later reconcile pass, cache warmer or backfill that stamps `fresh` is
    exactly the laundering defect 3 of the reference describes, and the only
    thing that catches it is a test that looks at every module.
    """
    package = Path(freshness.__file__).resolve().parent
    offenders = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(package.glob("*.py"))
        if path.name not in ("reanchor.py", "__init__.py")
    }

    writers = {
        name
        for name, source in offenders.items()
        if "DocumentFreshness.FRESH" in source
        and any(marker in source for marker in ("session.add", "UPDATE ", "session.exec("))
    }

    assert not writers, f"a FRESH stamp is written outside reanchor.py: {sorted(writers)}"
