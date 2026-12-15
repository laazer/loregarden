"""Five lost landings are recorded delivered by the main commits that carried them.

`loregarden_record_delivery` recorded the other four the 2026-12-15 audit found;
these five it refused (a stale remote ref, or a landing commit gone), so the
migration names each delivery, and touches nothing else.
"""

from __future__ import annotations

import pytest
from loregarden.db.versions.landing_deliveries_recorded import (
    DELIVERIES,
    m_landing_deliveries_recorded,
)
from sqlmodel import Session
from tests.tree_publish_helpers import make_workspace
from tests.worktree_helpers import make_repo, make_tree_ticket

FIRST, LANDING, DELIVERY = DELIVERIES[0]


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    return make_workspace(session, make_repo(tmp_path), "deliveries-recorded")


def test_each_unrecorded_ticket_points_at_its_delivery(session, workspace):
    tickets = [
        make_tree_ticket(session, workspace, ticket, landed_sha=landing, on_base_sha="")
        for ticket, landing, _ in DELIVERIES
    ]

    m_landing_deliveries_recorded(session.connection())
    session.commit()

    for ticket in tickets:
        session.refresh(ticket)
    assert [t.on_base_sha for t in tickets] == [delivery for _, _, delivery in DELIVERIES]


def test_the_five_are_the_ones_the_audit_named():
    assert {ticket for ticket, _, _ in DELIVERIES} == {
        "lg-improved-memory-804",
        "lg-bug-hole-574",
        "lg-milestone-that-1016",
        "lg-build-verification-521",
        "lg-bug-hole-689",
    }
    assert all(len(sha) == 40 for _, landing, delivery in DELIVERIES for sha in (landing, delivery))


@pytest.mark.parametrize(
    ("landed_sha", "on_base_sha"),
    [(LANDING, "abc"), ("another-landing", "")],
    ids=["recorded-since", "landed-again"],
)
def test_a_record_that_moved_since_the_audit_is_left_alone(
    session, workspace, landed_sha, on_base_sha
):
    """A delivery someone recorded since, or a new landing, is not the audit's to answer."""
    ticket = make_tree_ticket(
        session, workspace, FIRST, landed_sha=landed_sha, on_base_sha=on_base_sha
    )
    other = make_tree_ticket(session, workspace, "lg-other-1", landed_sha=LANDING, on_base_sha="")

    m_landing_deliveries_recorded(session.connection())
    session.commit()

    session.refresh(ticket)
    session.refresh(other)
    assert (ticket.on_base_sha, other.on_base_sha) == (on_base_sha, "")
