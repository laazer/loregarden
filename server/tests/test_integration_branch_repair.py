"""Triage can repair a tree's integration branch on request, and the card follows.

lg-external-harness-463's card listed 59 conflicting files, and its only advice
was to merge them by hand. main already held every one of those changes as the
#692 squash, so the right repair was to move the branch to main, a move the
dispatch path already made unasked and nothing let triage ask for.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.mcp.operation_tools import execute_operation_tool
from loregarden.mcp.tool_ids import AUTO_APPROVED_MCP_TOOLS, TRIAGE_OPS_MCP_TOOLS, McpTool
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    TicketState,
    WorkItemType,
)
from loregarden.services import integration_branch_health, integration_branch_repair
from loregarden.services.integration_branch_repair import RepairOutcome, repair_integration_branch
from loregarden.services.integration_conflict_card import report_integration_conflict
from loregarden.services.operations.spec import Caller, Transport
from loregarden.services.target_branch import resolve_target_branch
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session, select
from tests.worktree_helpers import commit_on, git, make_repo

BRANCH = "integration/ms"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, slug="repair", repo_path=str(repo))


@pytest.fixture(autouse=True)
def _fresh_sweep_state():
    integration_branch_health._PREVIEWS.clear()
    integration_branch_health._IN_FLIGHT.clear()
    yield
    integration_branch_health._PREVIEWS.clear()
    integration_branch_health._IN_FLIGHT.clear()


def _ticket(session, workspace, external_id, *, parent=None, kind=WorkItemType.TASK):
    return make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        title=external_id,
        work_item_type=kind,
        state=TicketState.IN_PROGRESS,
        parent_ticket_id=parent.id if parent else None,
    )


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """Milestone `ms` with child `b`; its integration branch cut from main."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    child = _ticket(session, workspace, "b", parent=ms)
    assert resolve_target_branch(session, child, workspace, repo_root=repo) == BRANCH
    return ms, child


def _tip(repo, ref):
    return git(repo, "rev-parse", ref).stdout.strip()


def _pending_cards(session, root):
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
            )
        ).all()
    )


def _squashed_then_edited(repo) -> str:
    """The branch's work reached main as a squash, and main then edited it: a
    real add/add conflict over work main already holds. Returns the squash."""
    commit_on(repo, BRANCH, "transport.py", "def detach():\n    pass\n")
    commit_on(repo, "main", "transport.py", "def detach():\n    pass\n")
    squash = _tip(repo, "main")
    commit_on(repo, "main", "transport.py", "def detach():\n    return 1\n")
    return squash


def test_a_branch_main_already_holds_is_reset_to_main_and_its_card_closes(session, repo, tree):
    ms, child = tree
    squash = _squashed_then_edited(repo)
    report_integration_conflict(session, ms, branch=BRANCH, base="main", files=("transport.py",))

    repair = repair_integration_branch(session, child)

    assert (repair.outcome, repair.root, repair.branch, repair.holder) == (
        RepairOutcome.RESET,
        "ms",
        BRANCH,
        squash,
    )
    assert _tip(repo, BRANCH) == _tip(repo, "main")
    assert _pending_cards(session, ms) == []


def test_a_clean_merge_merges_and_a_current_branch_moves_nothing(session, repo, tree):
    ms, _ = tree
    commit_on(repo, BRANCH, "tree.txt", "tree work\n")
    commit_on(repo, "main", "other.txt", "main work\n")

    merged = repair_integration_branch(session, ms)
    tip = _tip(repo, BRANCH)
    again = repair_integration_branch(session, ms)

    assert merged.outcome is RepairOutcome.MERGED
    git(repo, "merge-base", "--is-ancestor", "main", BRANCH)  # raises if main is not in it
    assert git(repo, "show", f"{BRANCH}:tree.txt").stdout == "tree work\n"
    assert again.outcome is RepairOutcome.CURRENT
    assert _tip(repo, BRANCH) == tip


def _real_conflict(repo):
    commit_on(repo, BRANCH, "shared.txt", "integration side\n")
    commit_on(repo, "main", "shared.txt", "main side\n")


def test_a_real_conflict_goes_to_the_merge_turn_and_the_branch_is_not_reset(session, repo, tree):
    ms, _ = tree
    _real_conflict(repo)
    before = _tip(repo, BRANCH)
    with (
        mock.patch.object(integration_branch_repair, "merge_turn_refusal", return_value=""),
        mock.patch.object(integration_branch_repair, "schedule_merge_turn") as schedule,
    ):
        repair = repair_integration_branch(session, ms)

    assert (repair.outcome, repair.files) == (RepairOutcome.MERGE_TURN_STARTED, ("shared.txt",))
    (turn,) = schedule.call_args.args
    assert (turn.root_id, turn.branch, turn.base) == (ms.id, BRANCH, "main")
    assert _tip(repo, BRANCH) == before


def test_a_conflict_no_turn_may_take_updates_the_card_with_why(session, repo, tree):
    ms, _ = tree
    _real_conflict(repo)
    before = _tip(repo, BRANCH)
    with (
        mock.patch.object(
            integration_branch_repair,
            "merge_turn_refusal",
            return_value="auto_resolve_conflicts is off for this tree",
        ),
        mock.patch.object(integration_branch_repair, "schedule_merge_turn") as schedule,
    ):
        repair = repair_integration_branch(session, ms)

    schedule.assert_not_called()
    assert repair.outcome is RepairOutcome.CONFLICTED
    assert repair.detail == "auto_resolve_conflicts is off for this tree"
    [card] = _pending_cards(session, ms)
    assert "auto_resolve_conflicts is off" in card.impact
    assert _tip(repo, BRANCH) == before


def test_a_tree_with_no_integration_branch_has_nothing_to_repair(session, workspace, repo):
    lone = _ticket(session, workspace, "lone", kind=WorkItemType.MILESTONE)

    repair = repair_integration_branch(session, lone)

    assert (repair.outcome, repair.branch) == (RepairOutcome.NO_BRANCH, "integration/lone")


def test_the_tool_is_a_triage_op_triage_needs_no_click_for(session, repo, tree):
    """Offered to triage, never to a pipeline stage, and auto-approved: gating it
    would file an approval in order to clear one."""
    ms, child = tree
    _squashed_then_edited(repo)

    payload = json.loads(
        execute_operation_tool(
            session,
            McpTool.REPAIR_INTEGRATION_BRANCH.value,
            {"ticket_id": child.id},
            Caller(transport=Transport.MCP),
        )
    )

    assert (payload["outcome"], payload["root"], payload["branch"]) == ("reset", "ms", BRANCH)
    assert McpTool.REPAIR_INTEGRATION_BRANCH in TRIAGE_OPS_MCP_TOOLS
    assert McpTool.REPAIR_INTEGRATION_BRANCH in AUTO_APPROVED_MCP_TOOLS
    assert _pending_cards(session, ms) == []


def _origin_ahead(repo, tmp_path) -> str:
    """An `origin` whose main holds a commit the local main ref does not.

    The checkout is parked off main so the fetch may move its ref, which is
    the shape a primary checkout is in while a tree lands: main is a ref it
    does not have checked out, and the remote keeps moving.
    """
    origin = tmp_path / "origin.git"
    git(origin.parent, "init", "-q", "--bare", "-b", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "parked")
    git(repo, "branch", "pub", "main")
    commit_on(repo, "pub", "from_the_remote.txt", "merged elsewhere\n")
    ahead = _tip(repo, "pub")
    git(repo, "push", "-q", "origin", "pub:main")
    git(repo, "branch", "-q", "-D", "pub")
    return ahead


def test_the_repair_takes_the_base_from_origin_before_it_reads_the_tips(
    session, repo, tree, tmp_path
):
    """A base ref behind the remote made the repair answer `current` forever.

    The publish cuts from the remote's base, so a repair measured against a
    stale local base says the branch is current while the publish that follows
    conflicts: lmkr-execution-leaves-10's local master sat at 0581b030 against
    origin's 5ed182a2, and the repair a person ran cleared nothing.
    """
    ms, _ = tree
    commit_on(repo, BRANCH, "tree.txt", "tree work\n")
    ahead = _origin_ahead(repo, tmp_path)

    repair = repair_integration_branch(session, ms)

    assert repair.outcome is RepairOutcome.MERGED
    assert _tip(repo, "main") == ahead
    git(repo, "merge-base", "--is-ancestor", ahead, BRANCH)  # raises if it did not take it
    assert git(repo, "show", f"{BRANCH}:tree.txt").stdout == "tree work\n"


def test_a_base_ref_the_remote_cannot_fast_forward_is_left_alone_and_said(repo, tmp_path, caplog):
    """A base with local commits the remote lacks is never rewritten by the fetch."""
    _origin_ahead(repo, tmp_path)
    commit_on(repo, "main", "local_only.txt", "not pushed\n")
    local_tip = _tip(repo, "main")

    with caplog.at_level("WARNING"):
        reason = integration_branch_repair.take_base_from_origin(repo, "main")

    assert reason
    assert _tip(repo, "main") == local_tip
    assert "could not take origin's" in caplog.text


def test_a_base_checked_out_in_the_repo_is_fast_forwarded_rather_than_left_stale(repo, tmp_path):
    """git refuses to fetch into a checked-out branch, and the base is normally checked out.

    The primary checkout rests on its base branch, so the refspec fetch was
    refused on every repair run there and the repair measured the branch
    against a base commits behind the remote. lg-carry-product-826 blocked
    three times on a land-verify whose failures origin/main had already fixed.
    """
    ahead = _origin_ahead(repo, tmp_path)
    git(repo, "checkout", "-q", "main")

    reason = integration_branch_repair.take_base_from_origin(repo, "main")

    assert reason == ""
    assert _tip(repo, "main") == ahead


def test_a_checked_out_base_with_local_commits_the_remote_lacks_is_still_left_alone(
    repo, tmp_path, caplog
):
    """--ff-only keeps the working-tree path as safe as the refspec fetch it stands in for."""
    _origin_ahead(repo, tmp_path)
    commit_on(repo, "main", "local_only.txt", "not pushed\n")
    git(repo, "checkout", "-q", "main")
    local_tip = _tip(repo, "main")

    with caplog.at_level("WARNING"):
        reason = integration_branch_repair.take_base_from_origin(repo, "main")

    assert reason
    assert _tip(repo, "main") == local_tip
    assert "could not take origin's" in caplog.text


def test_a_base_too_dirty_to_fast_forward_still_repairs_against_origins_tip(
    session, repo, tree, tmp_path
):
    """blobert, 2026-12-18: its checkout rests on main with uncommitted work.

    git refuses the fast-forward, and the repair then measured the branch
    against local main, ten commits behind origin, and answered `current` for
    five trees that lacked blobert#118. The branch takes origin's tip anyway;
    the checkout, its main ref and its uncommitted work are left as they were.
    """
    ms, _ = tree
    commit_on(repo, BRANCH, "tree.txt", "tree work\n")
    ahead = _origin_ahead(repo, tmp_path)
    git(repo, "checkout", "-q", "main")
    local_tip = _tip(repo, "main")
    (repo / "from_the_remote.txt").write_text("a person's work in progress\n")

    repair = repair_integration_branch(session, ms)

    assert repair.outcome is RepairOutcome.MERGED
    git(repo, "merge-base", "--is-ancestor", ahead, BRANCH)  # raises if it did not take it
    assert _tip(repo, "main") == local_tip
    assert (repo / "from_the_remote.txt").read_text() == "a person's work in progress\n"
