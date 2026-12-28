"""A done ticket a plain PR put on the base records that the base holds it.

`record_base_holdings` only asks about tickets `land_ticket` landed, so a ticket
delivered by an interactive session's branch — merged on GitHub by a person —
read "done, no landing recorded" forever (lg-carry-product-3276). The base's
history says which ticket each commit delivered, in the ``Ticket: <id>`` line
every PR body here carries.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import Delivery, TicketState
from loregarden.services.base_delivery import delivery_of
from loregarden.services.delivered_by_trailer import (
    all_deliveries_on_the_base,
    deliveries_on_the_base,
    record_deliveries,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.landing_invariants import (
    DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED as INVARIANT,
)
from sqlmodel import Session
from tests.tree_publish_helpers import make_workspace, repo_with_remote
from tests.worktree_helpers import git, make_tree_ticket


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "trailer-delivery")


def _commit_naming(repo, filename: str, message: str) -> str:
    (repo / filename).write_text(filename)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", "main")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _done(session, workspace, external_id):
    ticket = make_tree_ticket(session, workspace, external_id)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    return ticket


def test_a_done_ticket_named_by_a_commit_on_the_base_records_that_commit(session, workspace, repo):
    ticket = _done(session, workspace, "lg-outside-1")
    sha = _commit_naming(repo, "a.txt", "fix(thing): do it (#9)\n\nTicket: lg-outside-1\n")

    found = deliveries_on_the_base(session, workspace)

    assert [(d.ticket.id, d.commit, d.base) for d in found] == [(ticket.id, sha, "main")]
    assert record_deliveries(session, found) == 1
    session.refresh(ticket)
    # No `landed_sha`: that is a landing loregarden ran, and `land_verification_ran`
    # would report this one for the receipt it has no way to have.
    assert (ticket.landed_sha, ticket.on_base_sha) == ("", sha)
    view = delivery_of(session, ticket)
    assert (view.state, view.on_base_sha, view.base) == (Delivery.ON_BASE, sha, "main")


def test_an_open_ticket_a_commit_names_is_not_a_delivery(session, workspace, repo):
    """A commit on the way to a ticket names it too; only `done` reads as delivered."""
    ticket = make_tree_ticket(session, workspace, "lg-outside-2")
    _commit_naming(repo, "b.txt", "feat(x): part of it (#10)\n\nTicket: lg-outside-2\n")

    assert deliveries_on_the_base(session, workspace) == []
    session.refresh(ticket)
    assert ticket.on_base_sha == ""


def test_a_done_ticket_no_commit_names_records_nothing(session, workspace, repo):
    ticket = _done(session, workspace, "lg-outside-3")
    _commit_naming(repo, "c.txt", "chore: unrelated (#11)\n\nTicket: lg-somebody-else-4\n")

    assert deliveries_on_the_base(session, workspace) == []
    session.refresh(ticket)
    assert ticket.landed_sha == ""


def test_the_newest_commit_naming_it_is_the_one_recorded(session, workspace, repo):
    """Work delivered over several commits is held by the last of them."""
    ticket = _done(session, workspace, "lg-outside-5")
    _commit_naming(repo, "d.txt", "fix: first half (#12)\n\nTicket: lg-outside-5\n")
    last = _commit_naming(repo, "e.txt", "fix: second half (#13)\n\nTicket: lg-outside-5\n")

    assert record_deliveries(session, deliveries_on_the_base(session, workspace)) == 1
    session.refresh(ticket)
    assert ticket.on_base_sha == last


def test_a_ticket_that_already_landed_is_left_alone(session, workspace, repo):
    ticket = _done(session, workspace, "lg-outside-6")
    ticket.landed_sha = "a" * 40
    session.add(ticket)
    session.commit()
    _commit_naming(repo, "f.txt", "fix: it (#14)\n\nTicket: lg-outside-6\n")

    assert deliveries_on_the_base(session, workspace) == []


def test_a_workspace_with_no_repository_is_skipped_not_raised(session, repo, tmp_path):
    workspace = make_workspace(session, tmp_path / "not-a-repo", "no-repo-here")
    _done(session, workspace, "lg-outside-7")

    assert deliveries_on_the_base(session, workspace) == []
    assert all_deliveries_on_the_base(session) == []


def test_the_invariant_detects_and_repairs_it(session, workspace, repo):
    ticket = _done(session, workspace, "lg-outside-8")
    sha = _commit_naming(repo, "g.txt", "fix: it (#15)\n\nTicket: lg-outside-8\n")

    violations = INVARIANT.detect(session)

    assert [v.ticket_id for v in violations] == [ticket.id]
    assert sha[:12] in violations[0].detail
    assert INVARIANT.repair(session, violations) == 1
    session.refresh(ticket)
    assert ticket.on_base_sha == sha
    assert INVARIANT.detect(session) == []


def test_the_invariant_is_registered():
    assert INVARIANT in INVARIANTS
