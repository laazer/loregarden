"""Recording the base commit that delivered a ticket closed as shipped elsewhere.

`delivered_by_trailer` settles a done ticket whose own external id a commit on
the base names. A ticket closed as "already shipped under another ticket" is
named by nothing: the delivering commit names the other ticket, so the sweep
can never reach it and the initiative done ledger reads it as "done, no landing
recorded" forever (lg-carry-product-3287, found on lg-carry-product-888).
"""

from __future__ import annotations

import json

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import Delivery, TicketState, WorkItemType
from loregarden.models.domain.enums import utcnow
from loregarden.services.base_delivery import delivery_of
from loregarden.services.delivery_record import DeliveryNotOnTheBase, record_delivery
from loregarden.services.initiative_done_ledger import done_ledger
from loregarden.services.initiative_graph import build_plan
from loregarden.services.landing_state import IllegalLandingTransition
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
    return make_workspace(session, repo, "delivered-elsewhere")


def _pushed(repo, filename: str, message: str) -> str:
    """A commit on the base that names some *other* ticket, as PR #505 named one."""
    (repo / filename).write_text(filename)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", "main")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _unpushed(repo, filename: str) -> str:
    (repo / filename).write_text(filename)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"wip: {filename}")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def _done(session, workspace, external_id, **fields):
    ticket = make_tree_ticket(session, workspace, external_id, **fields)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    return ticket


WHY = "shipped as PR #505 under lg-other-1; tree_root.py on main holds the implementation"


def test_a_commit_naming_another_ticket_can_be_recorded_as_this_one_s_delivery(
    session, workspace, repo
):
    ticket = _done(session, workspace, "lg-elsewhere-1")
    sha = _pushed(
        repo, "root.txt", "fix(tree): never a landing root (#505)\n\nTicket: lg-other-1\n"
    )

    recorded = record_delivery(session, ticket, sha, WHY)

    assert (recorded.ticket, recorded.commit, recorded.base, recorded.written) == (
        "lg-elsewhere-1",
        sha,
        "main",
        True,
    )
    session.refresh(ticket)
    # `on_base_sha` alone: a landed_sha is a landing this control plane ran, and
    # `land_verification_ran` would report this one for a receipt it cannot have.
    assert (ticket.landed_sha, ticket.on_base_sha) == ("", sha)
    view = delivery_of(session, ticket)
    assert (view.state, view.on_base_sha, view.base) == (Delivery.ON_BASE, sha, "main")


def test_a_short_sha_and_a_ref_both_resolve_to_the_commit(session, workspace, repo):
    ticket = _done(session, workspace, "lg-elsewhere-2")
    sha = _pushed(repo, "short.txt", "fix: it (#506)\n\nTicket: lg-other-2\n")

    assert record_delivery(session, ticket, sha[:9], WHY).commit == sha


def test_a_commit_the_base_does_not_hold_is_refused(session, workspace, repo):
    """The whole point of asking git: a delivery no base took delivered nothing."""
    ticket = _done(session, workspace, "lg-elsewhere-3")
    sha = _unpushed(repo, "nowhere.txt")

    with pytest.raises(DeliveryNotOnTheBase, match="not in main's history"):
        record_delivery(session, ticket, sha, WHY)

    session.refresh(ticket)
    assert ticket.on_base_sha == ""


def test_a_commit_the_repository_does_not_have_is_refused(session, workspace, repo):
    ticket = _done(session, workspace, "lg-elsewhere-4")

    with pytest.raises(DeliveryNotOnTheBase, match="is not a commit"):
        record_delivery(session, ticket, "f" * 40, WHY)


def test_an_open_ticket_is_refused(session, workspace, repo):
    ticket = make_tree_ticket(session, workspace, "lg-elsewhere-5")
    sha = _pushed(repo, "open.txt", "fix: it (#507)\n\nTicket: lg-other-3\n")

    with pytest.raises(ValueError, match="not done"):
        record_delivery(session, ticket, sha, WHY)


def test_a_ticket_that_landed_through_the_pipeline_is_refused(session, workspace, repo):
    ticket = _done(session, workspace, "lg-elsewhere-6")
    ticket.landed_sha = "a" * 40
    session.add(ticket)
    session.commit()
    sha = _pushed(repo, "landed.txt", "fix: it (#508)\n\nTicket: lg-other-4\n")

    with pytest.raises(ValueError, match="landed through the pipeline"):
        record_delivery(session, ticket, sha, WHY)


def test_recording_the_same_commit_twice_changes_nothing(session, workspace, repo):
    ticket = _done(session, workspace, "lg-elsewhere-7")
    sha = _pushed(repo, "twice.txt", "fix: it (#509)\n\nTicket: lg-other-5\n")

    assert record_delivery(session, ticket, sha, WHY).written is True
    assert record_delivery(session, ticket, sha, WHY).written is False
    session.refresh(ticket)
    assert ticket.on_base_sha == sha


def test_a_second_commit_over_a_recorded_delivery_is_refused(session, workspace, repo):
    """Delivery is a fact about history, written once (`base_delivery`'s rule)."""
    ticket = _done(session, workspace, "lg-elsewhere-8")
    first = _pushed(repo, "one.txt", "fix: it (#510)\n\nTicket: lg-other-6\n")
    second = _pushed(repo, "two.txt", "fix: more (#511)\n\nTicket: lg-other-7\n")
    record_delivery(session, ticket, first, WHY)

    with pytest.raises(IllegalLandingTransition, match="delivered_only -> delivered_only"):
        record_delivery(session, ticket, second, WHY)


def test_a_reason_is_required_because_git_cannot_say_whose_work_it_is(session, workspace, repo):
    ticket = _done(session, workspace, "lg-elsewhere-9")
    sha = _pushed(repo, "why.txt", "fix: it (#512)\n\nTicket: lg-other-8\n")

    with pytest.raises(ValueError, match="how that was read"):
        record_delivery(session, ticket, sha, "   ")


def test_the_done_ledger_moves_it_out_of_done_no_landing_recorded(session, workspace, repo):
    """AC2's shape: the bucket the ticket sits in before and after the recording."""
    initiative = make_tree_ticket(session, None, "init-elsewhere", kind=WorkItemType.INITIATIVE)
    milestone = make_tree_ticket(
        session,
        workspace,
        "ms-elsewhere",
        kind=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    ticket = _done(session, workspace, "lg-elsewhere-10", parent_ticket_id=milestone.id)
    sha = _pushed(repo, "ledger.txt", "fix: it (#513)\n\nTicket: lg-other-9\n")

    before = done_ledger(session, build_plan(session, initiative, now=utcnow()))
    assert [i.external_id for i in before.done_not_landed] == ["lg-elsewhere-10"]
    assert not before.finished

    record_delivery(session, ticket, sha, WHY)

    after = done_ledger(session, build_plan(session, initiative, now=utcnow()))
    assert after.done_not_landed == []
    assert [i.external_id for i in after.on_base] == ["lg-elsewhere-10"]
    assert after.finished


def _over_mcp(session, **arguments) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_record_delivery",
            normalize_tool_arguments("loregarden_record_delivery", dict(arguments)),
        )
    )


def test_the_mcp_tool_records_the_delivery_and_refuses_an_open_ticket(session, workspace, repo):
    """The smoke test exempts this tool, so its MCP surface is proven here.

    A chat turn is the caller that has read the commit, so the tool is driven the
    way one reaches it: through `execute_tool`, un-orchestrated, by external id.
    """
    ticket = _done(session, workspace, "lg-elsewhere-20")
    sha = _pushed(repo, "over-mcp.txt", "fix: it (#514)\n\nTicket: lg-other-20\n")

    recorded = _over_mcp(session, ticket_id="lg-elsewhere-20", commit=sha, reason=WHY)
    assert recorded["commit"] == sha
    assert recorded["written"] is True
    assert delivery_of(session, ticket).on_base_sha == sha

    make_tree_ticket(session, workspace, "lg-elsewhere-21")
    with pytest.raises(ValueError, match="not done"):
        _over_mcp(session, ticket_id="lg-elsewhere-21", commit=sha, reason=WHY)


def _orphaned(repo, filename: str) -> str:
    """A landing commit no ref reaches: a branch squashed away without a settled ref.

    What `integration/lmkr-deployment-primitives-22` did to
    lmkr-deployment-primitives-25 and -87 on 2026-12-15.
    """
    git(repo, "checkout", "-q", "-b", "integration/lg-squashed-away")
    (repo / filename).write_text(filename)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"Land lg-elsewhere: {filename}")
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "-q", "-D", "integration/lg-squashed-away")
    return sha


def test_a_landing_no_ref_reaches_is_recorded_because_the_recorder_never_can(
    session, workspace, repo
):
    """`record_base_holdings` answers by ancestry against refs; there are none left here."""
    ticket = _done(session, workspace, "lg-elsewhere-10")
    ticket.landed_sha = _orphaned(repo, "orphan.txt")
    ticket.landed_branch = "integration/lg-squashed-away"
    session.add(ticket)
    session.commit()
    sha = _pushed(repo, "published.txt", "lg-squashed-away: the tree, squashed (#70)\n")

    recorded = record_delivery(session, ticket, sha, WHY)

    assert (recorded.commit, recorded.written) == (sha, True)
    session.refresh(ticket)
    assert ticket.on_base_sha == sha


def test_a_landing_a_ref_still_reaches_is_refused(session, workspace, repo):
    """While a ref reaches it, the recorder is the thing that answers."""
    ticket = _done(session, workspace, "lg-elsewhere-11")
    ticket.landed_sha = _unpushed(repo, "still-reachable.txt")
    session.add(ticket)
    session.commit()
    sha = _pushed(repo, "other.txt", "fix: it (#513)\n\nTicket: lg-other-9\n")

    with pytest.raises(ValueError, match="which a branch or settled ref still reaches"):
        record_delivery(session, ticket, sha, WHY)


def test_a_landing_only_a_stale_remote_tracking_ref_reaches_is_recorded(session, workspace, repo):
    """The recorder reads local branches and settled refs, never `refs/remotes/`.

    lg-improved-memory-804 and lg-bug-hole-574: their integration branches moved
    on locally, a stale `origin/integration/*` still reached each landing, and
    the guard refused both though nothing would ever settle them.
    """
    ticket = _done(session, workspace, "lg-elsewhere-12")
    ticket.landed_sha = _orphaned(repo, "stale-remote.txt")
    ticket.landed_branch = "integration/lg-squashed-away"
    session.add(ticket)
    session.commit()
    git(repo, "update-ref", "refs/remotes/origin/integration/lg-squashed-away", ticket.landed_sha)
    sha = _pushed(repo, "published.txt", "lg-squashed-away: the tree, squashed (#70)\n")

    recorded = record_delivery(session, ticket, sha, WHY)

    assert (recorded.commit, recorded.written) == (sha, True)


def test_a_landing_a_settled_ref_reaches_is_refused(session, workspace, repo):
    """A settled ref is one the recorder reads, so it is still the recorder's to answer."""
    ticket = _done(session, workspace, "lg-elsewhere-13")
    ticket.landed_sha = _orphaned(repo, "settled.txt")
    session.add(ticket)
    session.commit()
    git(repo, "update-ref", "refs/loregarden/settled/integration/lg-x/1", ticket.landed_sha)
    sha = _pushed(repo, "other.txt", "fix: it (#514)\n")

    with pytest.raises(ValueError, match="which a branch or settled ref still reaches"):
        record_delivery(session, ticket, sha, WHY)
