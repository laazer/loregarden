"""A publish card says how far the work got, and closes once the base holds it (1032).

463's #620, 2026-10-14: the publish pushed and opened a mergeable PR, and only
enabling auto-merge was refused. The merge step is now the merge queue's
admission (973), so the same shape is a queue that refuses the PR. The card said the work was "not on its way to
the base", suggested a push that had already succeeded, and stayed pending after
a person merged the PR by hand, because only another publish could close it and
the tree had nothing left to land.
"""

from __future__ import annotations

import json
import subprocess
from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    MergeQueueAdmission,
    WorkItemType,
    Workspace,
)
from loregarden.services import merge_queue, tree_publish_scheduler
from loregarden.services.approval_views import approval_to_view
from loregarden.services.git import git_automation
from loregarden.services.invariant_registry import PUBLISH_CARDS_CLOSE
from loregarden.services.land_ticket import land_ticket
from loregarden.services.orchestration import ApprovalService
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.tree_publish_scheduler import (
    close_published_cards,
    publish_and_settle,
    publish_card_title,
    report_publish_failure,
)
from loregarden.services.tree_ux_section import missing_card_title, report_missing_ux_answers
from sqlmodel import Session, select
from tests.tree_publish_helpers import repo_with_remote
from tests.worktree_helpers import commit_on, git, make_tree_ticket

PR = "https://github.com/example/repo/pull/7"
QUEUE_IT = "./scripts/loregarden-cli.sh mcp call loregarden_enqueue_merge ticket_id={}"
FULL_CHAIN = {"commit": True, "push": True, "tree_open_pr": True, "tree_auto_merge": True}


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="publish-card", name="publish card", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone whose one child's work has landed on its integration branch."""
    ms = make_tree_ticket(
        session,
        workspace,
        "ms",
        kind=WorkItemType.MILESTONE,
        git_automation_json=json.dumps(FULL_CHAIN),
    )
    child = make_tree_ticket(session, workspace, "c1", parent=ms)
    target = resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, target)
    commit_on(repo, child.branch, "c1.txt", "child work\n")
    assert land_ticket(session, child, workspace).ok
    return ms, target


def _gh(args, cwd):
    if args[:2] == ["pr", "list"]:
        return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
    assert args[:2] != ["pr", "merge"], "a tree's PR lands through the merge queue, never gh"
    return subprocess.CompletedProcess(args, 0, stdout=f"{PR}\n", stderr="")


def _cards(session, root) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == publish_card_title(root),
            )
        ).all()
    )


def _refused_auto_merge(session, workspace, ms) -> Approval:
    refusal = merge_queue.Admission(MergeQueueAdmission.NO_PULL_REQUEST, "no pull request")
    with (
        mock.patch.object(git_automation, "_gh", side_effect=_gh),
        mock.patch.object(merge_queue, "enqueue", return_value=refusal),
    ):
        outcome = publish_and_settle(session, ms, workspace)
    assert not outcome.ok and outcome.failed_step == "auto_merge"
    [card] = _cards(session, ms)
    return card


def test_an_auto_merge_refusal_names_the_open_pr_and_how_to_queue_it(session, workspace, tree):
    ms, target = tree

    card = _refused_auto_merge(session, workspace, ms)

    assert PR in card.impact
    assert "not on its way" not in card.impact
    assert card.tool_name == QUEUE_IT.format(ms.external_id)


@pytest.mark.parametrize("step", ["push", "open_pr", ""])
def test_no_failure_suggests_pushing_the_branch_by_hand(session, workspace, tree, step):
    """A hand push sends the branch's history, which the publish exists not to (958)."""
    ms, target = tree

    card = report_publish_failure(
        session, ms, PublishOutcome(ok=False, branch=target, detail="boom", failed_step=step)
    )

    assert "git push" not in card.tool_name
    assert f"loregarden_land_ticket ticket_id={ms.external_id}" in card.tool_name


def test_a_later_report_replaces_the_cards_action(session, workspace, tree):
    ms, target = tree
    report_publish_failure(
        session, ms, PublishOutcome(ok=False, branch=target, detail="boom", failed_step="push")
    )

    card = _refused_auto_merge(session, workspace, ms)

    assert card.tool_name == QUEUE_IT.format(ms.external_id)


def test_a_later_report_refreshes_the_one_card_and_announces_only_the_first(
    session, workspace, tree
):
    """The pending card is the same card, carrying the latest reason and its action;
    only filing it is news to the inbox."""
    ms, target = tree
    with mock.patch.object(tree_publish_scheduler.event_bus, "publish") as publish:
        first = report_publish_failure(
            session, ms, PublishOutcome(ok=False, branch=target, detail="boom", failed_step="push")
        )
        first_command = first.tool_name
        later = report_publish_failure(
            session,
            ms,
            PublishOutcome(
                ok=False, branch=target, detail="still down", failed_step="auto_merge", pr_url=PR
            ),
        )

    assert later.id == first.id
    [card] = _cards(session, ms)
    assert "still down" in card.impact and "boom" not in card.impact
    assert card.tool_name == QUEUE_IT.format(ms.external_id) != first_command
    assert json.loads(card.tool_input_json)["command"] == card.tool_name
    assert [call.args[1] for call in publish.call_args_list] == [EventType.APPROVAL_REQUESTED]
    assert publish.call_args.kwargs["payload"]["approval_id"] == first.id


def test_a_publish_from_any_path_closes_the_card(session, workspace, tree):
    ms, _ = tree
    _refused_auto_merge(session, workspace, ms)

    with mock.patch.object(git_automation, "_gh", side_effect=_gh):
        assert publish_and_settle(session, ms, workspace).ok

    assert _cards(session, ms) == []


def test_the_sweep_closes_the_card_once_the_pr_is_merged_by_hand(session, workspace, tree, repo):
    ms, target = tree
    _refused_auto_merge(session, workspace, ms)
    assert close_published_cards(session) == 0, "the base does not hold the work yet"
    assert len(_cards(session, ms)) == 1

    # A squash merge on GitHub: the branch's content, as one commit on the base.
    commit_on(repo, "main", "c1.txt", "child work\n")
    git(repo, "push", "-q", "origin", "main")

    assert close_published_cards(session) == 1
    assert _cards(session, ms) == []


def test_the_sweep_leaves_a_card_whose_work_is_not_on_the_base(session, workspace, tree, repo):
    ms, _ = tree
    _refused_auto_merge(session, workspace, ms)
    commit_on(repo, "main", "other.txt", "unrelated\n")

    assert close_published_cards(session) == 0
    assert len(_cards(session, ms)) == 1


def _pending_titled(session, root, title) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == title,
            )
        ).all()
    )


def test_the_sweep_closes_a_ux_answers_card_once_the_pr_is_merged(session, workspace, tree, repo):
    """#661, #692 and #733 merged with their cards pending: only a publish closed one,
    and a merged tree never publishes again."""
    ms, _ = tree
    with mock.patch.object(git_automation, "_gh", side_effect=_gh):
        assert publish_and_settle(session, ms, workspace).ok
    report_missing_ux_answers(session, ms, (), PR)
    assert close_published_cards(session) == 0, "the base does not hold the work yet"
    assert len(_pending_titled(session, ms, missing_card_title(ms))) == 1

    commit_on(repo, "main", "c1.txt", "child work\n")
    git(repo, "push", "-q", "origin", "main")

    assert close_published_cards(session) == 1
    assert _pending_titled(session, ms, missing_card_title(ms)) == []


def test_the_sweep_is_a_reconcile_step():
    assert PUBLISH_CARDS_CLOSE.name in [step.name for step in PERIODIC_STEPS]


# -- a person cannot close the card while the work is still unpublished ---------
#
# 13 publish cards were closed between 2026-10-01 and 2026-11-03. The 5 a person
# closed (4 approved, 1 ignored) all left the work unpublished, and once the card
# was gone nothing tracked it: 854's conflict was closed "approved" with the
# branch still unpublished.


def _close(session, card, how: str):
    svc = ApprovalService(session)
    if how == "ignore":
        return svc.ignore(card.id, reason="looks done")
    return svc.resolve(card.id, approved=how == "approve")


@pytest.mark.parametrize("how", ["approve", "reject"])
def test_a_card_whose_work_the_base_lacks_cannot_be_closed(session, workspace, tree, how):
    ms, target = tree
    card = _refused_auto_merge(session, workspace, ms)

    with pytest.raises(ValueError, match=f"does not hold the work on `{target}`"):
        _close(session, card, how)

    assert len(_cards(session, ms)) == 1


@pytest.mark.parametrize("how", ["approve", "ignore"])
def test_a_card_closes_once_the_remote_base_holds_the_work(session, workspace, tree, repo, how):
    """Merged on GitHub and not yet pulled: the guard fetches before it judges."""
    ms, _ = tree
    card = _refused_auto_merge(session, workspace, ms)
    before = git(repo, "rev-parse", "main").stdout.strip()
    commit_on(repo, "main", "c1.txt", "child work\n")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "reset", "-q", "--hard", before)
    git(repo, "update-ref", "-d", "refs/remotes/origin/main")

    _close(session, card, how)

    assert _cards(session, ms) == []


def test_a_card_closes_once_its_branch_is_deleted(session, workspace, tree, repo):
    """Deleting the branch is how work is abandoned on purpose: nothing is left to lose."""
    ms, target = tree
    card = _refused_auto_merge(session, workspace, ms)
    git(repo, "branch", "-D", target)

    _close(session, card, "approve")

    assert _cards(session, ms) == []


def test_an_unreachable_remote_keeps_the_card_open(session, workspace, tree, repo):
    ms, _ = tree
    card = _refused_auto_merge(session, workspace, ms)
    git(repo, "remote", "set-url", "origin", str(repo.parent / "gone.git"))

    with pytest.raises(ValueError, match="Could not check"):
        _close(session, card, "approve")

    assert len(_cards(session, ms)) == 1


def test_other_cards_are_not_checked(session, workspace, tree):
    ms, _ = tree
    other = Approval(
        ticket_id=ms.id,
        workspace_id=ms.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title="Something else",
        level="low",
        impact="",
        status=ApprovalStatus.PENDING,
    )
    session.add(other)
    session.commit()

    assert _close(session, other, "approve").status is ApprovalStatus.APPROVED


def test_a_card_whose_work_the_base_lacks_can_still_be_dismissed(session, workspace, tree):
    """Dismissing loses nothing: `unpublished_trees` finds the tree again."""
    ms, _ = tree
    card = _refused_auto_merge(session, workspace, ms)

    assert _close(session, card, "ignore").status is ApprovalStatus.IGNORED
    assert _cards(session, ms) == []


def test_only_a_publish_card_is_sent_as_self_closing(session, workspace, tree):
    """Its Approve was refused every time a person pressed it, so it offers none."""
    ms, _ = tree
    card = _refused_auto_merge(session, workspace, ms)
    other = Approval(
        ticket_id=ms.id,
        workspace_id=ms.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title="Something else",
        level="low",
        impact="",
        status=ApprovalStatus.PENDING,
    )
    session.add(other)
    session.commit()

    assert approval_to_view(session, card)["self_closing"] is True
    assert approval_to_view(session, other)["self_closing"] is False
