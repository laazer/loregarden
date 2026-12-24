"""A finished tree's integration branch reaches the base through the publish chain (771)."""

from __future__ import annotations

import json
import subprocess
from unittest import mock

import pytest
from loregarden.core import background
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    MergeQueueEntry,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services import tree_publish_scheduler
from loregarden.services.git import git_automation
from loregarden.services.git.git_automation_config import enabled_steps, resolve_git_automation
from loregarden.services.land_ticket import land_ticket
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.publish_tree import publish_tree
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session, select
from tests.tree_publish_helpers import repo_with_remote
from tests.worktree_helpers import (
    at_terminal_stage,
    blocking_text,
    commit_on,
    git,
    make_tree_ticket,
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="publish-tree", name="publish", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _sha(cwd, ref="HEAD"):
    return git(cwd, "rev-parse", ref).stdout.strip()


def _remote_sha(repo, branch):
    out = git(repo, "ls-remote", "origin", f"refs/heads/{branch}").stdout.split()
    return out[0] if out else ""


def _published(repo, branch) -> str:
    """The commit the remote holds as ``publish/<branch>``, asserted to be one
    commit cut from the remote's base tip whose tree is that base and the branch
    merged (958), and that nothing was pushed under the branch's own name."""
    head = _remote_sha(repo, publish_ref_for(branch))
    assert head, f"{branch} was not published"
    assert _remote_sha(repo, branch) == "", "the cut is never pushed as the branch itself"
    git(repo, "fetch", "-q", "origin", f"refs/heads/{publish_ref_for(branch)}")
    parents = git(repo, "rev-list", "--parents", "-n1", head).stdout.split()[1:]
    assert parents == [_sha(repo, "origin/main")], "one commit, on the remote's base tip"
    merged = git(repo, "merge-tree", "--write-tree", "origin/main", branch).stdout.split()[0]
    assert _sha(repo, f"{head}^{{tree}}") == merged, "the base and the branch, merged"
    return head


def _landed_tree(session, workspace, repo, policy=None):
    """A milestone with one child whose work has landed on the integration branch."""
    fields = {"git_automation_json": json.dumps(policy)} if policy else {}
    ms = make_tree_ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE, **fields)
    child = make_tree_ticket(session, workspace, "c1", parent=ms)
    target = resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, target)
    commit_on(repo, child.branch, "c1.txt", "child work\n")
    assert land_ticket(session, child, workspace).ok
    return ms, target


PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}


def test_the_root_pushes_its_integration_branch_and_records_the_tip(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    tip = _sha(repo, target)

    outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and not outcome.skipped
    assert _published(repo, target) != tip, "the cut is published, not the branch's history"
    assert outcome.pr_url == "", "open_pr is off: the PR stays a person's decision"
    session.refresh(ms)
    assert (ms.landed_branch, ms.landed_sha) == (target, tip)
    # The landing it records carries the receipt for the cut it verified: five
    # published roots had none, and `land_verification_ran` reported each.
    [receipt] = session.exec(
        select(Artifact.content_json).where(
            Artifact.ticket_id == ms.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION
        )
    ).all()
    assert json.loads(receipt)["candidate_sha"] == _published(repo, target)


def test_publishing_runs_once_per_tip(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    first = publish_tree(session, ms, workspace)
    assert first.ok and not first.skipped

    with mock.patch.object(git_automation, "_push", wraps=git_automation._push) as push:
        second = publish_tree(session, ms, workspace)

    assert second.ok and second.skipped
    push.assert_not_called()


def test_a_non_root_ticket_publishes_nothing(session, workspace, repo):
    ms = make_tree_ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    child = make_tree_ticket(session, workspace, "c1", parent=ms)
    outcome = publish_tree(session, child, workspace)
    assert outcome.ok and outcome.skipped and outcome.branch == ""


def test_a_root_finishing_its_workflow_publishes_and_marks_done(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    at_terminal_stage(session, ms)

    OrchestrationService(session).advance_stage(ms)

    session.refresh(ms)
    assert ms.state == TicketState.DONE
    _published(repo, target)


def test_a_push_failure_blocks_the_root_with_the_reason(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    git(repo, "remote", "set-url", "--push", "origin", str(repo.parent / "no-such-remote.git"))
    at_terminal_stage(session, ms)

    OrchestrationService(session).advance_stage(ms)

    session.refresh(ms)
    assert ms.state == TicketState.BLOCKED
    recorded = blocking_text(session, ms)
    assert "push failed" in recorded and "no-such-remote" in recorded, "git's own words"
    assert ms.landed_sha == ""


def test_with_open_pr_on_a_single_pr_is_opened_from_the_integration_branch(
    session, workspace, repo
):
    ms, target = _landed_tree(
        session, workspace, repo, {"commit": True, "push": True, "open_pr": True}
    )
    calls: list[list[str]] = []

    def fake_gh(args, cwd):
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
        return subprocess.CompletedProcess(
            args, 0, stdout="https://github.com/example/repo/pull/1\n", stderr=""
        )

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok
    assert outcome.pr_url == "https://github.com/example/repo/pull/1"
    create = next(c for c in calls if c[:2] == ["pr", "create"])
    assert create[create.index("--head") + 1] == publish_ref_for(target)
    assert create[create.index("--base") + 1] == "main"
    assert "ms" in create[create.index("--title") + 1]
    assert not any(c[:2] == ["pr", "merge"] for c in calls), "auto_merge stays off"


def test_a_milestone_under_an_initiative_publishes_its_own_branch_on_completion(
    session, workspace, repo
):
    """An initiative never completes as a tree; its milestones still must."""
    initiative = Ticket(
        external_id="init-pub",
        title="init",
        workspace_id=None,
        work_item_type=WorkItemType.INITIATIVE,
    )
    session.add(initiative)
    session.commit()
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    ms.parent_ticket_id = initiative.id
    session.add(ms)
    session.commit()
    assert target == "integration/ms"
    at_terminal_stage(session, ms)

    OrchestrationService(session).advance_stage(ms)

    session.refresh(ms)
    assert ms.state == TicketState.DONE
    _published(repo, target)
    assert (ms.landed_branch, ms.landed_sha) == (target, _sha(repo, target))


def test_a_ticket_with_no_tree_publishes_its_own_branch_on_completion(session, workspace, repo):
    """Its target is the base, so nothing lands on an integration branch for it."""
    ticket = make_tree_ticket(session, workspace, "solo", git_automation_json=json.dumps(PUSH_ONLY))
    git(repo, "branch", ticket.branch, "main")
    tip = commit_on(repo, ticket.branch, "solo.txt", "solo work\n")
    at_terminal_stage(session, ticket)

    OrchestrationService(session).advance_stage(ticket)

    session.refresh(ticket)
    assert ticket.state == TicketState.DONE
    _published(repo, ticket.branch)
    assert (ticket.landed_branch, ticket.landed_sha) == (ticket.branch, tip)


def test_a_ticket_whose_branch_adds_nothing_publishes_nothing(session, workspace, repo):
    """A ticket that committed nothing has no branch worth a push, and a PR would fail."""
    ticket = make_tree_ticket(session, workspace, "solo", git_automation_json=json.dumps(PUSH_ONLY))
    git(repo, "branch", ticket.branch, "main")
    at_terminal_stage(session, ticket)

    OrchestrationService(session).advance_stage(ticket)

    session.refresh(ticket)
    assert ticket.state == TicketState.DONE
    assert _remote_sha(repo, publish_ref_for(ticket.branch)) == ""


# --- 958: publish after every landing, not when the root finishes -------------------
#
# Publishing only at completion kept an integration branch alive as long as its
# milestone; 491's had 29 commits unpublished since 09-21 when it last
# conflicted with main.


@pytest.fixture(autouse=True)
def _fresh_scheduler():
    tree_publish_scheduler._IN_FLIGHT.clear()
    tree_publish_scheduler._AGAIN.clear()
    yield
    tree_publish_scheduler._IN_FLIGHT.clear()
    tree_publish_scheduler._AGAIN.clear()


def _child_at_terminal_stage(session, workspace, repo, policy):
    """A milestone (carrying ``policy``) whose child is about to finish and land."""
    ms = make_tree_ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    ms.git_automation_json = json.dumps(policy)
    session.add(ms)
    session.commit()
    child = make_tree_ticket(session, workspace, "c1", parent=ms)
    target = resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, target)
    commit_on(repo, child.branch, "c1.txt", "child work\n")
    at_terminal_stage(session, child)
    return ms, child, target


def _publish_cards(session, root):
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == tree_publish_scheduler.publish_card_title(root),
            )
        ).all()
    )


def test_a_child_landing_publishes_the_tree_before_the_root_finishes(session, workspace, repo):
    ms, child, target = _child_at_terminal_stage(session, workspace, repo, PUSH_ONLY)

    OrchestrationService(session).advance_stage(child)

    session.refresh(child)
    session.refresh(ms)
    assert child.state == TicketState.DONE
    assert ms.state != TicketState.DONE, "the root is still open; only its branch went out"
    tip = _sha(repo, target)
    _published(repo, target)
    assert (ms.landed_branch, ms.landed_sha) == (target, tip)


def test_tree_switches_open_the_trees_pr_and_queue_it_and_leave_chat_push_only(
    session, workspace, repo
):
    policy = {"commit": True, "push": True, "tree_open_pr": True, "tree_auto_merge": True}
    ms, target = _landed_tree(session, workspace, repo, policy)
    calls: list[list[str]] = []

    def fake_gh(args, cwd):
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
        return subprocess.CompletedProcess(
            args, 0, stdout="https://github.com/example/repo/pull/7\n", stderr=""
        )

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.pr_url.endswith("/pull/7")
    create = next(c for c in calls if c[:2] == ["pr", "create"])
    assert create[create.index("--head") + 1] == publish_ref_for(target)
    assert not [c for c in calls if c[:2] == ["pr", "merge"]], "the merge queue merges, not gh"
    [queued] = session.exec(select(MergeQueueEntry)).all()
    assert (queued.ticket_id, queued.pr_number) == (ms.id, 7)
    assert (queued.source_branch, queued.pr_head_branch) == (target, publish_ref_for(target))
    # The chain a chat turn runs is the plain one: no PR, no merge.
    assert enabled_steps(resolve_git_automation(workspace, ms)) == ["commit", "push"]


# --- what is published: one signed commit cut from the base (958) ---------------------
#
# 2026-10-14: 917's ticket branch, cut before 491's branch moved to main, landed
# and brought back seven unsigned commits from September. Publishing pushed the
# branch's history, refused it for those commits, and held every later landing
# in the tree back with them.


def _has_signature(repo, sha) -> bool:
    return any(
        line.startswith("gpgsig")
        for line in git(repo, "cat-file", "commit", sha).stdout.split("\n\n", 1)[0].splitlines()
    )


@pytest.fixture
def signing(repo, tmp_path):
    """Sign with a real SSH key, as the live repository does (`gpg.format ssh`)."""
    key = tmp_path / "signing_key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
    )
    git(repo, "config", "gpg.format", "ssh")
    git(repo, "config", "user.signingkey", str(key))
    git(repo, "config", "commit.gpgsign", "true")
    return key


def test_unsigned_history_is_published_as_one_signed_commit(session, workspace, repo, signing):
    git(repo, "config", "commit.gpgsign", "false")
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    landed = git(repo, "rev-list", f"main..{target}").stdout.split()
    assert landed and not any(_has_signature(repo, sha) for sha in landed), "unsigned history"
    git(repo, "config", "commit.gpgsign", "true")

    outcome = publish_tree(session, ms, workspace)

    assert outcome.ok, outcome.detail
    head = _published(repo, target)
    assert _has_signature(repo, head)
    assert git(repo, "rev-list", head, "^main").stdout.split() == [head], (
        "none of the branch's own commits reach the remote"
    )


def test_a_branch_behind_the_base_does_not_revert_what_the_base_gained(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    commit_on(repo, "main", "later.txt", "on main after the branch was cut\n")
    git(repo, "push", "-q", "origin", "main")

    assert publish_tree(session, ms, workspace).ok

    head = _published(repo, target)
    files = git(repo, "ls-tree", "--name-only", head).stdout.split()
    assert {"later.txt", "c1.txt"} <= set(files)


def test_the_cut_is_from_the_remotes_base_not_a_stale_local_one(session, workspace, repo):
    """The PR merges into the remote's base. A cut from a local base the checkout
    never pulled carries a diff against old work and conflicts there (#692)."""
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    commit_on(repo, "main", "later.txt", "merged on the remote\n")
    git(repo, "push", "-q", "origin", "main")
    remote_main = _sha(repo, "main")
    git(repo, "reset", "-q", "--hard", "HEAD~1")  # the checkout never pulled it

    assert publish_tree(session, ms, workspace).ok

    head = _published(repo, target)
    assert _sha(repo, f"{head}~1") == remote_main != _sha(repo, "main")
    assert "later.txt" in git(repo, "ls-tree", "--name-only", head).stdout.split()


def test_a_base_that_cannot_be_fetched_publishes_nothing_and_says_why(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    git(repo, "remote", "set-url", "origin", str(repo.parent / "no-such-remote.git"))

    outcome = publish_tree(session, ms, workspace)

    assert not outcome.ok
    assert "could not fetch main" in outcome.detail and "no-such-remote" in outcome.detail
    session.refresh(ms)
    assert ms.landed_sha == ""


def test_a_branch_that_conflicts_with_the_base_is_not_published(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    commit_on(repo, "main", "c1.txt", "main's own c1\n")
    git(repo, "push", "-q", "origin", "main")

    outcome = publish_tree(session, ms, workspace)

    assert not outcome.ok
    assert "conflicts with main in c1.txt" in outcome.detail
    assert _remote_sha(repo, publish_ref_for(target)) == ""


def test_a_new_landing_republishes_over_the_last_cut(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    assert publish_tree(session, ms, workspace).ok
    first = _published(repo, target)
    commit_on(repo, target, "more.txt", "a second landing\n")

    assert publish_tree(session, ms, workspace).ok

    second = _published(repo, target)
    assert second != first
    assert "more.txt" in git(repo, "ls-tree", "--name-only", second).stdout.split()


def test_a_push_that_races_the_publish_is_not_overwritten(session, workspace, repo):
    """The publish keeps what someone pushed after it read the ref, and reports a skip.

    It used to come back `ok=False, "push failed"`, because the lease was read
    inside `push_commit_as` microseconds before the push and the race had to be
    injected there. The lease is now the publish ref as it stood BEFORE the cut
    (`read_publish_lease`), the window is the whole verification, and a landing
    that finds the ref moved past it ends `ok=True, skipped=True` without pushing
    — a failure here files a "Publish again" card, sending a person to republish
    a tree the winner already published (lg-milestone-that-3350). The detail of
    both halves is `test_superseded_landing.py`'s; this keeps the guarantee the
    name states.
    """
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    verify = publish_tree_module._verify_cut

    def racing(*args, **kwargs):
        verdict = verify(*args, **kwargs)
        # Someone publishes this tree while this landing's cut is verified.
        git(repo, "push", "-q", "origin", f"main:refs/heads/{publish_ref_for(target)}")
        return verdict

    with mock.patch.object(publish_tree_module, "_verify_cut", racing):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.skipped, outcome.detail
    assert _remote_sha(repo, publish_ref_for(target)) == _sha(repo, "main"), (
        "the racing push is kept"
    )


def test_a_failed_publish_after_a_landing_files_a_card_and_a_later_one_closes_it(
    session, workspace, repo
):
    ms, child, target = _child_at_terminal_stage(session, workspace, repo, PUSH_ONLY)
    remote = git(repo, "remote", "get-url", "origin").stdout.strip()
    git(repo, "remote", "set-url", "--push", "origin", str(repo.parent / "no-such-remote.git"))

    OrchestrationService(session).advance_stage(child)

    session.refresh(child)
    assert child.state == TicketState.DONE, "the landing succeeded; the publish is the tree's"
    [card] = _publish_cards(session, ms)
    assert "push failed" in card.impact and "no-such-remote" in card.impact

    git(repo, "remote", "set-url", "--push", "origin", remote)
    tree_publish_scheduler.schedule_tree_publish(ms.id, workspace.id)

    assert _publish_cards(session, ms) == []
    _published(repo, target)


def test_a_landing_during_a_publish_publishes_again_after_it(session, workspace, repo):
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    publishes: list[str] = []
    real = tree_publish_scheduler.publish_tree

    def publish_and_land_again(session_, root, workspace_):
        publishes.append(root.id)
        if len(publishes) == 1:
            # Another child lands while this publish runs.
            tree_publish_scheduler.schedule_tree_publish(root.id, workspace_.id)
        return real(session_, root, workspace_)

    with mock.patch.object(
        tree_publish_scheduler, "publish_tree", side_effect=publish_and_land_again
    ):
        tree_publish_scheduler.schedule_tree_publish(ms.id, workspace.id)

    assert publishes == [ms.id, ms.id]
    assert tree_publish_scheduler._IN_FLIGHT == set()


def test_a_draining_server_publishes_nothing_and_says_so():
    with (
        mock.patch.object(tree_publish_scheduler, "is_draining", return_value=True),
        mock.patch.object(tree_publish_scheduler, "run_tree_publish") as run,
        mock.patch.object(tree_publish_scheduler, "logger") as log,
    ):
        tree_publish_scheduler.schedule_tree_publish("root-1", "ws-1")

    run.assert_not_called()
    log.warning.assert_called_once()
    assert tree_publish_scheduler._IN_FLIGHT == set()


def test_a_publish_already_running_is_asked_again_rather_than_run_twice():
    tree_publish_scheduler._IN_FLIGHT.add("root-1")
    with mock.patch.object(tree_publish_scheduler, "run_tree_publish") as run:
        tree_publish_scheduler.schedule_tree_publish("root-1", "ws-1")

    run.assert_not_called()
    assert tree_publish_scheduler._AGAIN == {"root-1"}


def test_one_ask_again_buys_exactly_one_more_publish():
    tree_publish_scheduler._AGAIN.add("root-1")
    publishes: list[str] = []

    def publish_once(root_id, _ws):
        assert len(publishes) < 3, "the ask was never consumed"
        publishes.append(root_id)

    with mock.patch.object(tree_publish_scheduler, "_publish_once", side_effect=publish_once):
        tree_publish_scheduler.run_tree_publish("root-1", "ws-1")

    assert publishes == ["root-1", "root-1"]


def test_a_publish_is_marked_running_before_it_starts():
    seen: list[bool] = []
    with mock.patch.object(
        tree_publish_scheduler,
        "run_tree_publish",
        side_effect=lambda root_id, _ws: seen.append(
            tree_publish_scheduler.publish_in_flight(root_id)
        ),
    ):
        tree_publish_scheduler.schedule_tree_publish("root-1", "ws-1")

    assert seen == [True]


def test_outside_sync_mode_the_publish_runs_on_its_own_thread():
    with (
        mock.patch.dict("os.environ", {"LOREGARDEN_SYNC_RUNS": "0"}),
        mock.patch.object(tree_publish_scheduler, "run_tree_publish") as run,
        mock.patch.object(background.threading, "Thread") as thread,
    ):
        tree_publish_scheduler.schedule_tree_publish("root-1", "ws-1")

    run.assert_not_called()
    assert thread.call_args.kwargs["target"] is run
    thread.return_value.start.assert_called_once()


def test_a_thread_that_cannot_start_is_not_left_marked_running():
    with (
        mock.patch.dict("os.environ", {"LOREGARDEN_SYNC_RUNS": "0"}),
        mock.patch.object(background.threading, "Thread") as thread,
    ):
        thread.return_value.start.side_effect = RuntimeError("can't start new thread")
        with pytest.raises(RuntimeError):
            tree_publish_scheduler.schedule_tree_publish("root-1", "ws-1")

    assert tree_publish_scheduler._IN_FLIGHT == set()


def test_a_branch_whose_work_reached_the_base_by_a_squash_publishes_nothing(
    session, workspace, repo
):
    """Right after a tree's PR squash-merges, the branch is not an ancestor of the
    base, but it adds nothing to it; a push would open an empty PR."""
    ms, target = _landed_tree(session, workspace, repo, PUSH_ONLY)
    commit_on(repo, "main", "c1.txt", "child work\n")  # the squash of the tree's PR
    git(repo, "push", "-q", "origin", "main")

    outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.skipped
    assert _remote_sha(repo, publish_ref_for(target)) == ""


def test_a_merged_pr_on_the_branch_is_not_taken_for_an_open_one(session, workspace, repo):
    """lg-initiatives-cross-724: #411 merged weeks earlier from the same branch."""
    ms, target = _landed_tree(
        session, workspace, repo, {"commit": True, "push": True, "tree_open_pr": True}
    )
    calls: list[list[str]] = []

    def fake_gh(args, cwd):
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            assert "--state" in args and args[args.index("--state") + 1] == "open"
            return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
        if args[:2] == ["pr", "view"]:  # what the merged PR would have answered
            return subprocess.CompletedProcess(
                args, 0, stdout="https://github.com/example/repo/pull/411\n", stderr=""
            )
        return subprocess.CompletedProcess(
            args, 0, stdout="https://github.com/example/repo/pull/412\n", stderr=""
        )

    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh):
        outcome = publish_tree(session, ms, workspace)

    assert outcome.ok and outcome.pr_url.endswith("/pull/412")
    assert any(call[:2] == ["pr", "create"] for call in calls)
