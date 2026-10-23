"""An ACTIVE `worktrees` row whose recorded checkout is gone, on the timer.

lg-external-harness-1452, AC2 — the re-entry half of the fix. The self-repair
force-removed the directory and left the row ACTIVE, so the control plane went
on believing a checkout existed at a path that no longer held one. Closing the
writer is the fix; this is the invariant that catches the state anyway.

Its re-entry policy is `EXPECTED` rather than `DEFECT`, and that is a decision
rather than a shrug: after the fix no writer in the tree can reach this state,
but an operator running `git worktree remove` by hand is a legitimate and
un-guardable way in. `DEFECT` would escalate every one of those to a bug at the
first ticket.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    InvariantReentry,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo


@pytest.fixture(name="INVARIANT")
def invariant_fixture():
    """Resolved here rather than at import, so a module that has not registered
    it yet fails these tests and nothing else in the suite's collection."""
    from loregarden.services import invariant_registry

    return invariant_registry.ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    ws = Workspace(slug="proj", name="proj", repo_path=str(make_repo(tmp_path)))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _row(session, workspace, *, path: str, external_id: str) -> Worktree:
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title="Add the thing",
        branch=f"loregarden/{external_id}",
        state=TicketState.IN_PROGRESS,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    run = AgentRun(
        run_code=f"run-{external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    row = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        parent_branch="main",
        worktree_path=path,
        branch=ticket.branch,
        state=WorktreeState.ACTIVE,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@pytest.fixture(name="orphan")
def orphan_fixture(session, workspace, tmp_path) -> Worktree:
    """The state: the row says ACTIVE, and nothing is at the path it records."""
    return _row(session, workspace, path=str(tmp_path / "gone"), external_id="lg-orphan")


@pytest.fixture(name="live")
def live_fixture(session, workspace, tmp_path) -> Worktree:
    """A row whose checkout is right where it says — the one that must be left alone."""
    repo = Path(workspace.repo_path)
    tree = repo.parent / ".worktrees" / "live"
    tree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-q", "-b", "loregarden/lg-live", str(tree))
    return _row(session, workspace, path=str(tree), external_id="lg-live")


def test_the_detector_lists_an_active_row_whose_checkout_is_gone(INVARIANT, session, orphan, live):
    violations = list(INVARIANT.detect(session))

    assert [v.subject_id for v in violations] == [orphan.id]
    assert orphan.worktree_path in violations[0].detail, (
        "the finding names the path, because that is what a person goes and looks at"
    )
    assert violations[0].ticket_id == orphan.ticket_id


def test_the_repair_settles_the_row_and_leaves_the_live_checkout_alone(
    INVARIANT, session, orphan, live
):
    """Settled through the existing `worktree_lifecycle` path, not a second one."""
    repaired = INVARIANT.repair(session, list(INVARIANT.detect(session)))

    assert repaired == 1
    session.refresh(orphan)
    session.refresh(live)
    assert orphan.state == WorktreeState.CLEANUP.value
    assert live.state == WorktreeState.ACTIVE.value
    assert Path(live.worktree_path).is_dir()


def test_one_pass_leaves_nothing_for_the_next(INVARIANT, session, orphan):
    INVARIANT.repair(session, list(INVARIANT.detect(session)))

    assert list(INVARIANT.detect(session)) == []


def test_a_cleanup_row_with_no_directory_is_not_a_violation(
    INVARIANT, session, workspace, tmp_path
):
    """Only ACTIVE rows claim a checkout. A settled row saying nothing is there
    is the row agreeing with the disk, which is the goal state, not the bug."""
    row = _row(session, workspace, path=str(tmp_path / "already-gone"), external_id="lg-settled")
    row.state = WorktreeState.CLEANUP
    session.add(row)
    session.commit()

    assert list(INVARIANT.detect(session)) == []


def test_the_invariant_is_registered_scheduled_and_honest_about_its_reentry(INVARIANT):
    """AC2. Registered in `invariant_registry` and scheduled in `INVARIANTS`."""
    from loregarden.services.invariant_registry import INVARIANTS

    assert INVARIANT in INVARIANTS
    assert INVARIANT.name == "active_worktree_rows_have_their_checkout"
    assert INVARIANT.ticket == "lg-external-harness-1452"
    assert INVARIANT.reentry is InvariantReentry.EXPECTED
    assert "by hand" in INVARIANT.expected_because, (
        "the legitimate way in is an operator removing a checkout outside the control plane"
    )
    assert isinstance(INVARIANT.since, date)
