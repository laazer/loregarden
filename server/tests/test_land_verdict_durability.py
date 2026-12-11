"""A landing's verdict is durable before its integration ref moves (lg-workflow-integrity-3253).

`land_ticket` used to file the land-verification receipt on its way out, after
the ref move, the move ledger and `landed_sha`: four separate durable writes. A
process killed after the ref move lost the passing verdict for good, because the
re-land found the branch already contained, ran no suite, and could only write a
`disabled` row, or nothing once `landed_sha` had committed. `land_verification_ran`
then reported a landing that had passed.

The crash-point harness (`test_crashpoints_land_ticket.py`) proves the end state
at every crash point; these pin the two rules that produce it.
"""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.services.git import git_merge_noco
from loregarden.services.land_ticket import LandSkip, land_ticket
from loregarden.services.land_verification import RECEIPT_PASSED
from sqlmodel import Session
from tests import land_receipt_helpers as helpers
from tests.land_receipt_helpers import PASSING_SUITE


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def test_the_verdict_is_filed_before_the_integration_ref_moves(session, tmp_path):
    """At the moment `update-ref` runs, the passing receipt for that very candidate
    is already committed: no crash past the ref move can lose it."""
    landing = helpers.build(session, tmp_path, "durable", commands=[PASSING_SUITE])
    filed_at_the_move: list[list[tuple[str, str]]] = []
    real_move = git_merge_noco._move  # noqa: SLF001

    def move(repo_root, branch, new, old, mover):
        if branch == landing.target:
            with Session(session.get_bind()) as reader:
                filed_at_the_move.append(
                    [
                        (helpers.content(r)["status"], helpers.content(r)["candidate_sha"])
                        for r in helpers.receipts(reader, landing.ticket)
                    ]
                    + [("candidate", new)]
                )
        return real_move(repo_root, branch, new, old, mover)

    with mock.patch.object(git_merge_noco, "_move", move):
        result = land_ticket(session, landing.ticket, landing.workspace)

    assert result.ok and result.landed_sha, result
    assert len(filed_at_the_move) == 1, filed_at_the_move
    *receipts, (_, candidate) = filed_at_the_move[0]
    assert receipts == [(RECEIPT_PASSED, candidate)], (
        f"when {landing.target} moved to {candidate[:12]} the receipts read {receipts}"
    )
    assert candidate == result.landed_sha


def test_a_re_land_past_a_recorded_verdict_adds_no_unverified_row(session, tmp_path):
    """The re-land after a crash between the ref move and `landed_sha`: the target
    already holds the branch, so no suite runs, and the verdict the first pass
    filed for that commit stays the landing's only receipt."""
    landing = helpers.build(session, tmp_path, "reland", commands=[PASSING_SUITE])
    first = land_ticket(session, landing.ticket, landing.workspace)
    assert first.ok and first.landed_sha, first
    # What a process killed before `_record` committed leaves: the ref moved, the
    # receipt filed, and no landing stamped on the ticket.
    landing.ticket.landed_sha = ""
    landing.ticket.landed_branch = ""
    session.add(landing.ticket)
    session.commit()

    again = land_ticket(session, landing.ticket, landing.workspace)

    session.refresh(landing.ticket)
    assert again.ok and again.skipped is LandSkip.ALREADY_LANDED, again
    assert landing.ticket.landed_sha == first.landed_sha
    statuses = [helpers.content(r)["status"] for r in helpers.receipts(session, landing.ticket)]
    assert statuses == [RECEIPT_PASSED], statuses
