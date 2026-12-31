"""A published tree is re-tested on the base as it is now, and a red one is repaired.

On 2026-12-07 the three merge-queue failures were all clean merges whose tests
failed on the current tip (#1166, #1136, #1162), each on a tree that had waited
days with nothing re-testing it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
    TicketState,
    WaitingTreeArtifactKind,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services import integration_merge_agent, waiting_tree_check
from loregarden.services.waiting_tree_check import (
    card_title,
    check_waiting_trees,
    is_due,
    run_check,
    waiting_trees,
)
from sqlmodel import Session, select
from tests.worktree_helpers import commit_on, git, make_repo

BRANCH = "integration/ms"
#: Fails exactly when main's collision is present and the branch has not fixed it.
SUITE = (
    "sh -c 'if [ -f broken.txt ] && [ ! -f fix.txt ]; then "
    'echo "FAILED tests/test_x.py::test_collision"; exit 1; fi\''
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(autouse=True)
def _no_check_running():
    waiting_tree_check._RUNNING.clear()
    yield
    waiting_tree_check._RUNNING.clear()


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="waiting", name="waiting", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _sha(repo, ref: str) -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


@pytest.fixture(name="root")
def root_fixture(session, workspace, repo):
    """Milestone `ms`, its tree landed on `integration/ms` and published at that tip."""
    git(repo, "branch", BRANCH, "main")
    commit_on(repo, BRANCH, "landed.txt", "a landed ticket's work\n")
    root = Ticket(
        external_id="ms",
        workspace_id=workspace.id,
        title="ms",
        branch="loregarden/ms",
        state=TicketState.DONE,
        work_item_type=WorkItemType.MILESTONE,
        landed_branch=BRANCH,
        landed_sha=_sha(repo, BRANCH),
        git_automation_json=json.dumps({"land_verify_commands": [SUITE]}),
    )
    session.add(root)
    session.commit()
    session.refresh(root)
    return root


def _checks(session, root) -> list[dict]:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == root.id, Artifact.kind == WaitingTreeArtifactKind.CHECK)
        .order_by(Artifact.created_at)
    ).all()
    return [json.loads(row.content_json) for row in rows]


def _cards(session, root) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == card_title(BRANCH, "main"),
            )
        ).all()
    )


def _only_tree(session, workspace):
    [tree] = waiting_trees(session, workspace)
    return tree


def test_a_tree_the_base_moved_past_is_checked_once_and_its_pass_recorded(
    session, workspace, repo, root
):
    assert waiting_trees(session, workspace) == [], "the base has not moved: nothing waits"
    commit_on(repo, "main", "unrelated.txt", "main moved\n")

    assert len(check_waiting_trees(session)) == 1

    [check] = _checks(session, root)
    assert check["outcome"] == "passed"
    assert (check["branch_sha"], check["base_sha"]) == (_sha(repo, BRANCH), _sha(repo, "main"))
    assert check_waiting_trees(session) == [], "the same tips are not checked twice"
    assert _sha(repo, BRANCH) == root.landed_sha, "a check moves nothing"


def test_a_base_that_moves_again_waits_the_interval_but_a_moved_branch_does_not(
    session, workspace, repo, root
):
    commit_on(repo, "main", "unrelated.txt", "main moved\n")
    check_waiting_trees(session)
    commit_on(repo, "main", "unrelated.txt", "main moved again\n")
    tree = _only_tree(session, workspace)
    now = utcnow()

    assert not is_due(session, tree, now=now)
    assert is_due(session, tree, now=now + waiting_tree_check.CHECK_INTERVAL)

    commit_on(repo, BRANCH, "landed.txt", "another landing\n")
    root.landed_sha = _sha(repo, BRANCH)
    session.add(root)
    session.commit()
    assert is_due(session, _only_tree(session, workspace), now=now)


def _fix_the_collision(*args, tree, failing, **kwargs) -> str:
    _fix_the_collision.failing = failing
    (tree / "fix.txt").write_text("adapted to main's change\n")
    git(tree, "add", "fix.txt")
    return "Adapted the branch to main's broken.txt."


def test_a_red_tree_goes_to_the_merge_turn_with_its_failure_and_moves_once_fixed(
    session, workspace, repo, root
):
    commit_on(repo, "main", "broken.txt", "main's change the branch collides with\n")

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_fix_the_collision):
        check_waiting_trees(session)

    [check] = _checks(session, root)
    assert check["outcome"] == "failed"
    assert "test_collision" in _fix_the_collision.failing
    assert git(repo, "merge-base", "--is-ancestor", "main", BRANCH).returncode == 0
    assert git(repo, "cat-file", "-e", f"{BRANCH}:fix.txt").returncode == 0
    assert _cards(session, root) == [], "the turn fixed it: nothing for a person"


def test_turns_that_change_nothing_run_out_into_a_card_that_closes_once_it_passes(
    session, workspace, repo, root
):
    commit_on(repo, "main", "broken.txt", "main's change the branch collides with\n")
    before = _sha(repo, BRANCH)

    run_check(_only_tree(session, workspace))  # conftest's stub turn stages nothing

    assert _sha(repo, BRANCH) == before
    assert _cards(session, root) == [], "one turn is left"
    tree, now = _only_tree(session, workspace), utcnow()
    assert not is_due(session, tree, now=now)
    assert is_due(session, tree, now=now + waiting_tree_check.RETRY), "checked again for it"
    run_check(tree)
    assert not is_due(session, tree, now=now + waiting_tree_check.CHECK_INTERVAL), "carded now"
    [card] = _cards(session, root)
    assert "changed nothing" in card.impact
    assert SUITE in card.impact

    commit_on(repo, "main", "fix.txt", "main fixed it on its side\n")
    run_check(_only_tree(session, workspace))

    assert [c["outcome"] for c in _checks(session, root)] == ["failed", "failed", "passed"]
    assert _cards(session, root) == []


def _carded(session, workspace, repo) -> None:
    commit_on(repo, "main", "broken.txt", "main's change the branch collides with\n")
    run_check(_only_tree(session, workspace))
    run_check(_only_tree(session, workspace))


def test_a_card_closes_once_its_tree_no_longer_waits(session, workspace, repo, root):
    """lg-run-durability-314's card outlived the merge of its PR #1622."""
    _carded(session, workspace, repo)
    check_waiting_trees(session)
    assert len(_cards(session, root)) == 1, "still waiting, still red"

    git(repo, "merge", "-q", "--squash", BRANCH)
    git(repo, "commit", "-q", "-m", "squash-merged PR")
    check_waiting_trees(session)

    assert _cards(session, root) == []


def test_a_card_closes_once_its_branch_is_gone(session, workspace, repo, root):
    _carded(session, workspace, repo)
    git(repo, "branch", "-D", BRANCH)
    check_waiting_trees(session)
    assert _cards(session, root) == []


def test_a_queued_unpublished_merged_or_unconfigured_tree_is_not_waiting(
    session, workspace, repo, root
):
    commit_on(repo, "main", "unrelated.txt", "main moved\n")
    assert len(waiting_trees(session, workspace)) == 1

    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        ticket_id=root.id,
        pr_number=7,
        head_sha=root.landed_sha,
        position=1,
        state=MergeQueueState.QUEUED,
        source_branch=BRANCH,
    )
    session.add(entry)
    session.commit()
    assert waiting_trees(session, workspace) == [], "the queue tests it itself"
    entry.state = MergeQueueState.FAILED
    session.add(entry)
    session.commit()
    assert len(waiting_trees(session, workspace)) == 1, "a finished entry no longer runs it"

    root.git_automation_json = "{}"
    session.add(root)
    session.commit()
    assert waiting_trees(session, workspace) == [], "no land verification: nothing to run"

    root.git_automation_json = json.dumps({"land_verify_commands": [SUITE]})
    commit_on(repo, BRANCH, "landed.txt", "an unpublished landing\n")
    session.add(root)
    session.commit()
    assert waiting_trees(session, workspace) == [], "unpublished: the publish is next"

    root.landed_sha = _sha(repo, BRANCH)
    git(repo, "merge", "-q", "--squash", BRANCH)
    git(repo, "commit", "-q", "-m", "squash-merged PR")
    session.add(root)
    session.commit()
    assert waiting_trees(session, workspace) == [], "the base holds the work: merged"


def test_a_check_a_time_limit_stopped_gets_no_turn_until_it_is_red_again(
    session, workspace, repo, root
):
    root.git_automation_json = json.dumps({"land_verify_commands": ["sh -c 'exit 124'"]})
    session.add(root)
    session.commit()
    commit_on(repo, "main", "broken.txt", "main moved\n")

    with mock.patch.object(integration_merge_agent, "_run_agent", return_value="Fine.") as turn:
        check_waiting_trees(session)
        turn.assert_not_called()
        tree = _only_tree(session, workspace)
        assert is_due(session, tree, now=utcnow() + waiting_tree_check.RETRY)
        run_check(tree)

    turn.assert_called_once()
    assert [c["exit_code"] for c in _checks(session, root)] == [124, 124]
    assert _cards(session, root) == []


def test_a_check_that_could_not_run_is_recorded_as_such_and_retried_later(
    session, workspace, repo, root
):
    root.git_automation_json = json.dumps({"land_verify_commands": ["loregarden-no-such-binary"]})
    session.add(root)
    session.commit()
    commit_on(repo, "main", "broken.txt", "main moved\n")

    with mock.patch.object(integration_merge_agent, "_run_agent") as turn:
        check_waiting_trees(session)

    turn.assert_not_called()
    [check] = _checks(session, root)
    assert check["outcome"] == "unavailable"
    assert _cards(session, root) == []
    tree = _only_tree(session, workspace)
    now = utcnow()
    assert not is_due(session, tree, now=now)
    assert is_due(session, tree, now=now + timedelta(minutes=31))


@pytest.mark.parametrize("merging", [True, False])
def test_the_brief_says_a_build_in_this_tree_does_not_reach_the_check(merging: bool):
    """Two blob-rust-terrain-108 turns built a gitignored library, staged nothing, and stopped."""
    brief = integration_merge_agent._failing_brief(
        branch="integration/x",
        base="main",
        tips=("a" * 40, "b" * 40),
        about="",
        failing="libterrain_gdext.dylib (no such file)",
        previous="",
        budget="",
        merging=merging,
    )

    assert "new checkout that holds only committed files" in brief
    assert "make the script that needs the file build it, and stage that script" in brief
    assert "Run tests in the foreground" in brief


def test_a_turn_that_only_built_an_ignored_file_is_told_the_check_will_not_have_it(
    session, workspace, repo, root
):
    """blob-rust-terrain-108: two turns each built the missing library and left no change."""
    commit_on(repo, "main", ".gitignore", "target/\n__pycache__/\n")
    commit_on(repo, "main", "broken.txt", "main's change the branch collides with\n")
    told: list[str] = []

    def build_by_hand(*args, tree, refused, **kwargs) -> str:
        told.append(refused)
        for made in ("target/lib.dylib", "__pycache__/x.pyc"):
            (tree / made).parent.mkdir()
            (tree / made).write_text("built\n")
        return "Built the library; it passes here."

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=build_by_hand):
        for _ in range(2):
            run_check(_only_tree(session, workspace))

    first, second = told
    assert first == ""
    assert "gitignored files that no commit carries: target/." in second
    assert "make the script that needs it build it" in second
    assert "__pycache__" not in second
    [card] = _cards(session, root)
    assert "no commit carries: target/." in card.impact


def test_a_turn_that_built_nothing_is_not_told_it_did(session, workspace, repo, root):
    _carded(session, workspace, repo)
    [card] = _cards(session, root)
    assert "gitignored" not in card.impact
