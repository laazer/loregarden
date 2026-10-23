"""The one path -> row -> receipt-gate decision, as its own seam.

lg-external-harness-1452. `branch_triage_service._release_checkout` was the
only place that turned a filesystem path into a gate answer, and it was
private to a 1150-line operator-facing service — so the checkout self-repair
on the live stage-dispatch path, which needed exactly the same decision, ran
`git worktree remove --force` instead and destroyed uncommitted work.

Moving it to `services/checkout_release.py` is what gives both callers one
answer. These tests are about that seam's contract, not about branch triage:
the fields three operator surfaces read are unchanged, and a path the
`worktrees` table does not know about is REPORTED rather than performed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    RemovalOutcome,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from sqlmodel import Session, select
from tests.worktree_helpers import git, grant_receipt, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="stray")
def stray_fixture(repo: Path) -> Path:
    """A checkout git has registered and the `worktrees` table has never heard of.

    Measured on live 2026-10-23: 44 git-registered worktrees against 54 ACTIVE
    rows, with 11 registered paths holding no ACTIVE row at all. Eleven trees
    the gate refuses where the self-repair used to force-remove.
    """
    tree = repo.parent / ".worktrees" / "stray"
    tree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-q", "-b", "feature/stray", str(tree))
    (tree / "draft.txt").write_text("nobody has seen this\n")
    return tree


def _receipted(session, workspace, repo: Path, branch: str = "loregarden/lg-1") -> Worktree:
    """A checkout with everything the gate asks for: a row, an owner, a landing."""
    ticket = Ticket(
        external_id="lg-1",
        workspace_id=workspace.id,
        title="Add the thing",
        branch=branch,
        state=TicketState.IN_PROGRESS,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    run = AgentRun(
        run_code="run-lg-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)

    tree = repo.parent / ".worktrees" / "lg-1"
    tree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-q", "-b", branch, str(tree))
    (tree / "work.txt").write_text("real work\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "work")

    row = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        parent_branch="main",
        worktree_path=str(tree),
        branch=branch,
        state=WorktreeState.ACTIVE,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    grant_receipt(session, ticket, repo, branch=branch)
    return row


def test_a_path_with_no_active_row_is_refused_with_no_receipt(session, workspace, repo, stray):
    """AC2. The premise is a *record*, so with no record there is nothing to perform.

    There is no owner to resolve a receipt for, no claim to read and no row to
    write the refusal on. Removing it anyway is the defect this ticket closes.
    """
    from loregarden.services.checkout_release import release_checkout

    report = release_checkout(session, repo, str(stray))

    assert report.outcome is RemovalOutcome.REFUSED
    assert report.reason == "no_receipt"
    assert report.path == str(stray)
    assert report.detail, "a refusal that says nothing cannot be acted on"
    assert stray.is_dir()
    assert (stray / "draft.txt").read_text() == "nobody has seen this\n"
    assert session.exec(select(Worktree)).all() == [], "a refusal writes no row"


def test_a_receipted_checkout_is_released_and_its_row_settled(session, workspace, repo):
    """The other side. A gate that refuses everything is not a gate."""
    from loregarden.services.checkout_release import release_checkout

    row = _receipted(session, workspace, repo)
    tree = Path(row.worktree_path)

    report = release_checkout(session, repo, str(tree))

    assert report.outcome is RemovalOutcome.DELETED
    assert report.reason == ""
    assert not tree.exists()
    session.refresh(row)
    assert row.state == WorktreeState.CLEANUP.value


def test_uncommitted_work_is_refused_even_with_a_receipt_on_record(session, workspace, repo):
    """The premise the self-repair never asked: is there work in there?"""
    from loregarden.services.checkout_release import release_checkout

    row = _receipted(session, workspace, repo)
    tree = Path(row.worktree_path)
    (tree / "in-flight.txt").write_text("an agent was mid-stage here\n")

    report = release_checkout(session, repo, str(tree))

    assert report.outcome is RemovalOutcome.REFUSED
    assert tree.is_dir()
    assert (tree / "in-flight.txt").read_text() == "an agent was mid-stage here\n"


def test_branch_triage_and_the_self_repair_read_one_definition(session, workspace, repo, stray):
    """A move, not a redesign.

    `branch_triage_service` imports the names back and keeps calling them by
    the same name, because three operator surfaces read `WorktreeRemoval`'s
    fields and `as_payload`. Two modules holding two spellings of "no
    worktrees row" is how the next drift starts.
    """
    from loregarden.services import branch_triage_service, checkout_release

    assert branch_triage_service.WorktreeRemoval is checkout_release.WorktreeRemoval

    through_triage = branch_triage_service.remove_branch_worktree(
        session, workspace, "feature/stray", str(stray)
    )
    through_the_seam = checkout_release.release_checkout(session, repo, str(stray))

    assert through_triage.outcome is through_the_seam.outcome
    assert through_triage.reason == through_the_seam.reason
    assert through_triage.detail == through_the_seam.detail


def test_the_payload_three_surfaces_read_is_unchanged(session, workspace, repo, stray):
    """`as_payload`'s keys are a wire contract; the move may not touch them."""
    from loregarden.services.checkout_release import release_checkout

    payload = release_checkout(session, repo, str(stray)).as_payload("feature/stray")

    assert set(payload) == {
        "branch",
        "removed_path",
        "outcome",
        "reason",
        "detail",
        "parked_path",
    }
    assert payload["outcome"] == RemovalOutcome.REFUSED.value
