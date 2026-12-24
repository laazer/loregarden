"""A dependency is satisfied when its work is reachable, not when its ticket is done (770)."""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services import dependency_readiness
from loregarden.services.dependency_readiness import (
    UnmetReason,
    unmet_prerequisites_for_start,
)
from loregarden.services.integration_branch_moves import mover
from loregarden.services.land_ticket import land_ticket
from loregarden.services.target_branch import (
    TargetBranchError,
    refresh_integration_branch,
    resolve_target_branch,
)
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from sqlmodel import Session
from tests.worktree_helpers import commit_on, git, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="readiness", name="readiness", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(
    session, workspace, external_id, *, parent=None, state=TicketState.IN_PROGRESS, kind=None
):
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=external_id,
        branch=f"loregarden/{external_id}",
        parent_ticket_id=parent.id if parent else None,
        state=state,
        work_item_type=kind or WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _sha(cwd, ref="HEAD"):
    return git(cwd, "rev-parse", ref).stdout.strip()


def _depends(session, dependent, prerequisite):
    TicketDependencyService(session).add_dependency(dependent.id, prerequisite.id)
    session.commit()


def _reasons(session, ticket, workspace):
    return {
        e.ticket.external_id: e.reason
        for e in unmet_prerequisites_for_start(session, ticket, workspace)
    }


# --- the four readiness outcomes ------------------------------------------------


def test_a_prerequisite_still_in_progress_is_not_done(session, workspace, repo):
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)

    assert _reasons(session, b, workspace) == {"a": UnmetReason.NOT_DONE}


def test_a_done_prerequisite_whose_branch_never_landed_is_not_landed(session, workspace, repo):
    """The 181 -> 182 case: done, and the dependent cannot see a line of it."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")

    unmet = unmet_prerequisites_for_start(session, b, workspace)

    assert [(e.ticket.external_id, e.reason, e.target) for e in unmet] == [
        ("a", UnmetReason.NOT_LANDED, target)
    ]


def test_many_prerequisites_read_branch_tips_once(session, workspace, repo):
    """Every branch the verdicts need is read in one `for-each-ref`, not three per prerequisite."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    dependent = _ticket(session, workspace, "z", parent=ms)
    target = resolve_target_branch(session, dependent, workspace, repo_root=repo)
    for name, state in [
        ("a", TicketState.DONE),
        ("b", TicketState.IN_PROGRESS),
        ("c", TicketState.DONE),
    ]:
        prerequisite = _ticket(session, workspace, name, parent=ms, state=state)
        _depends(session, dependent, prerequisite)
        if state is TicketState.DONE:
            git(repo, "branch", prerequisite.branch, target)
            commit_on(repo, prerequisite.branch, f"{name}.txt", f"{name}'s work\n")

    with mock.patch.object(
        dependency_readiness, "read_branch_tips", wraps=dependency_readiness.read_branch_tips
    ) as read:
        unmet = unmet_prerequisites_for_start(session, dependent, workspace)

    assert sorted((e.ticket.external_id, e.reason) for e in unmet) == [
        ("a", UnmetReason.NOT_LANDED),
        ("b", UnmetReason.NOT_DONE),
        ("c", UnmetReason.NOT_LANDED),
    ]
    assert read.call_count == 1


def test_a_landed_prerequisite_is_satisfied(session, workspace, repo):
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, a, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")
    assert _reasons(session, b, workspace) == {"a": UnmetReason.NOT_LANDED}

    assert land_ticket(session, a, workspace).ok

    assert _reasons(session, b, workspace) == {}


def test_a_prerequisite_whose_work_reached_main_by_hand_is_satisfied(session, workspace, repo):
    """Every ticket closed before landing existed has an empty landed_sha. Its
    commits are on main anyway; the column is not the evidence, the graph is."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", state=TicketState.DONE)  # top-level, older
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    git(repo, "branch", a.branch, "main")
    commit_on(repo, a.branch, "a.txt", "a's work\n")
    git(repo, "merge", "-q", "--no-ff", "-m", "merged by a person", a.branch)

    assert a.landed_sha == ""
    assert _reasons(session, b, workspace) == {}


def _landed_then_moved_to_main(session, workspace, repo, *, squashed: bool):
    """951's shape: landed on the tree's branch, which then moved onto main."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, a, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")
    assert land_ticket(session, a, workspace).ok
    if squashed:
        commit_on(repo, "main", "a.txt", "a's work\n")  # the tree's PR, squash-merged
    git(repo, "branch", "-f", target, "main")
    return b


def test_work_that_reached_main_by_squash_is_landed(session, workspace, repo):
    """951 -> 954, 2026-10-16: 951's branch shares no commit with main after #620's
    squash, and the integration branch had moved onto main, so 954 waited on
    work main already held."""
    b = _landed_then_moved_to_main(session, workspace, repo, squashed=True)

    assert _reasons(session, b, workspace) == {}


def test_work_neither_branch_holds_is_still_not_landed(session, workspace, repo):
    b = _landed_then_moved_to_main(session, workspace, repo, squashed=False)

    assert _reasons(session, b, workspace) == {"a": UnmetReason.NOT_LANDED}


def test_wont_do_and_planning_only_and_other_workspace_are_judged_by_state(
    session, workspace, repo
):
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    b = _ticket(session, workspace, "b", parent=ms)
    abandoned = _ticket(session, workspace, "abandoned", state=TicketState.WONT_DO)
    planning = _ticket(session, workspace, "planning", state=TicketState.DONE)  # no branch
    other_ws = Workspace(slug="elsewhere", name="elsewhere", repo_path="/nowhere")
    session.add(other_ws)
    session.commit()
    elsewhere = _ticket(session, other_ws, "elsewhere-1", state=TicketState.DONE)
    for prereq in (abandoned, planning, elsewhere):
        _depends(session, b, prereq)

    assert _reasons(session, b, workspace) == {}


# --- the integration branch keeps up with the base -------------------------------


def test_cutting_a_ticket_brings_its_integration_branch_up_to_main(session, workspace, repo):
    """A prerequisite in another tree reaches main through that tree's publish;
    without this the dependent's integration branch never sees it."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    b = _ticket(session, workspace, "b", parent=ms)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    before = _sha(repo, target)
    landed_elsewhere = commit_on(repo, "main", "other.txt", "another tree's work\n")

    again = resolve_target_branch(session, b, workspace, repo_root=repo)

    assert again == target
    assert _sha(repo, target) != before
    assert git(repo, "merge-base", "--is-ancestor", landed_elsewhere, target).returncode == 0
    assert git(repo, "branch", "--show-current").stdout.strip() == "main", "no checkout moved"


def test_a_refresh_that_conflicts_refuses_to_cut_the_ticket(session, workspace, repo):
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    b = _ticket(session, workspace, "b", parent=ms)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    commit_on(repo, target, "shared.txt", "integration side\n")
    commit_on(repo, "main", "shared.txt", "main side\n")

    with pytest.raises(TargetBranchError, match="shared.txt"):
        resolve_target_branch(session, b, workspace, repo_root=repo)


def test_refresh_is_a_no_op_when_the_base_has_not_moved(session, workspace, repo):
    git(repo, "branch", "integration/x", "main")
    move = mover(session, workspace, writer="test.refresh", why="refresh", repo_root=repo)
    assert refresh_integration_branch(repo, "integration/x", "main", move=move) is False
    assert _sha(repo, "integration/x") == _sha(repo, "main")


def test_siblings_in_a_milestone_under_an_initiative_see_each_others_landed_work(
    session, workspace, repo
):
    initiative = Ticket(
        external_id="init-ready",
        title="init",
        workspace_id=None,
        work_item_type=WorkItemType.INITIATIVE,
    )
    session.add(initiative)
    session.commit()
    ms = _ticket(session, workspace, "ms", parent=initiative, kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, a, workspace, repo_root=repo)
    assert target == "integration/ms"
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")
    assert _reasons(session, b, workspace) == {"a": UnmetReason.NOT_LANDED}

    assert land_ticket(session, a, workspace).ok

    assert _reasons(session, b, workspace) == {}


# --- the machine-readable surface is frozen (lg-milestone-that-779 AC8) ----------


def test_the_mcp_blocked_by_entry_keeps_its_reason_and_target_and_gains_no_remedy(
    session, workspace, repo
):
    """Agents parse `blocked_by`. 779 adds an operator remedy to the
    orchestrator's prose hold line (`builtin_orchestrator._why`); this payload
    is a different reader and must not pick it up.
    """
    from loregarden.services.tickets.ticket_state_payload import blocked_by_summaries

    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    a = _ticket(session, workspace, "a", parent=ms, state=TicketState.DONE)
    b = _ticket(session, workspace, "b", parent=ms)
    _depends(session, b, a)
    target = resolve_target_branch(session, b, workspace, repo_root=repo)
    git(repo, "branch", a.branch, target)
    commit_on(repo, a.branch, "a.txt", "a's work\n")
    assert _reasons(session, b, workspace) == {"a": UnmetReason.NOT_LANDED}

    entries = blocked_by_summaries(session, b)

    assert [e["external_id"] for e in entries] == ["a"]
    assert entries[0]["reason"] == "not_landed"
    assert entries[0]["needs_landing_on"] == target
    assert not any("loregarden_land_ticket" in str(value) for value in entries[0].values()), (
        f"the remedy clause belongs to the prose hold line only: {entries[0]}"
    )


def test_an_initiatives_blocked_by_lists_its_unfinished_prerequisites(session):
    """An initiative has no workspace to land in, so it is blocked by what is not done."""
    from loregarden.services.tickets.ticket_state_payload import blocked_by_summaries

    def initiative(external_id: str, state: TicketState) -> Ticket:
        ticket = Ticket(
            external_id=external_id,
            workspace_id=None,
            title=external_id,
            state=state,
            work_item_type=WorkItemType.INITIATIVE,
        )
        session.add(ticket)
        session.commit()
        session.refresh(ticket)
        return ticket

    later = initiative("later", TicketState.BACKLOG)
    _depends(session, later, initiative("open-first", TicketState.IN_PROGRESS))
    _depends(session, later, initiative("done-first", TicketState.DONE))

    assert [e["external_id"] for e in blocked_by_summaries(session, later)] == ["open-first"]
