"""What the shipped orchestration profiles actually authorise git to do.

`git_automation` is exercised everywhere with a hand-built `GitAutomationConfig`,
which proves the chain works and proves nothing about the policy real runs get.
That gap has a cost: a chat thread only commits because `loregarden.yaml` says
so, and deleting those two lines turns the publish step back into a no-op that
every other test still passes. The reply would go on saying where the work is,
so it would not even be silent — just useless.

So these read the files as shipped.
"""

from __future__ import annotations

import subprocess
from unittest import mock

import pytest
from loregarden.models.domain import Workspace
from loregarden.services.git.git_automation_config import enabled_steps, resolve_git_automation
from loregarden.services.publish_tree import tree_chain


def _workspace(slug: str) -> Workspace:
    return Workspace(slug=slug, name=slug, repo_path=".")


def test_loregarden_commits_and_pushes_a_chat_threads_work():
    """The policy behind `chat_publish.publish_chat_turn` reaching the remote.

    Without `commit`, an acting turn leaves its work uncommitted on the thread's
    branch — a branch whose contents exist only in a working tree, which is the
    failure the worktree sandbox was built to end rather than relocate. Without
    `push`, they exist only on this machine.
    """
    config = resolve_git_automation(_workspace("loregarden"))

    assert config.commit is True
    assert config.push is True
    assert config.worktree is True


def test_loregarden_opens_a_pull_request_for_a_chat_thread_and_never_merges_it():
    """Push and open a PR, and no further.

    Push-only was the leak: a chat turn's work sat on `chat/<thread>` and reached
    main only if someone knew to open a PR for it. Opening one asks nothing of a
    person; merging still does, so `auto_merge` stays off for chat turns.
    """
    config = resolve_git_automation(_workspace("loregarden"))

    assert enabled_steps(config) == ["commit", "push", "open_pr"]
    assert config.auto_merge is False


def test_loregarden_publishes_a_tree_with_a_pr_that_merges_on_green():
    """958: a tree's PR opens with its first landing and merges when the ruleset's
    required checks pass. Chat turns open a PR but never auto-merge (above)."""
    config = resolve_git_automation(_workspace("loregarden"))

    assert enabled_steps(tree_chain(config)) == ["commit", "push", "open_pr", "auto_merge"]


def test_blobert_publishes_its_trees_with_a_pr_that_goes_to_the_merge_queue():
    """Asked for on 2026-12-31, after ten done tickets sat in four PRs nobody queued. The
    queue runs its `.loregarden/merge-checks.yaml`, so `main` need not require checks."""
    config = resolve_git_automation(_workspace("blobert"))

    assert enabled_steps(config) == ["commit", "push"]
    assert enabled_steps(tree_chain(config)) == ["commit", "push", "open_pr", "auto_merge"]
    assert config.auto_merge is False


def test_blobert_verifies_a_landing_with_room_for_a_slow_godot_run():
    """The suite's own 300s guard cut off a passing run on a busy machine (2026-12-31), and
    a timeout reads as a failed landing, so a repair agent was sent after no defect."""
    commands = resolve_git_automation(_workspace("blobert")).land_verify_commands

    [godot] = [c for c in commands if c.endswith("land_verify.sh godot")]
    assert "GODOT_TEST_TIMEOUT_SECONDS=1200" in godot.split()


def test_loremaker_publishes_its_trees_with_a_pr_that_goes_to_the_merge_queue():
    """Asked for on 2026-12-31, after six done tickets sat in two PRs nobody queued. The
    queue runs its `.loregarden/merge-checks.yaml`, so `master` need not require checks."""
    config = resolve_git_automation(_workspace("loremaker"))

    assert enabled_steps(config) == ["commit", "push"]
    assert enabled_steps(tree_chain(config)) == ["commit", "push", "open_pr", "auto_merge"]
    assert config.auto_merge is False
    assert config.worktree is True


def test_tinkercg_publishes_its_trees_with_a_pr_that_goes_to_the_merge_queue():
    """Asked for on 2026-12-31. The queue runs tinkercg's `.loregarden/merge-checks.yaml`,
    so its plan having no required checks does not matter."""
    config = resolve_git_automation(_workspace("tinkercg"))

    assert enabled_steps(config) == ["commit", "push"]
    assert enabled_steps(tree_chain(config)) == ["commit", "push", "open_pr", "auto_merge"]
    assert config.auto_merge is False


def test_lore_eden_publishes_its_trees_with_a_pr_that_merges_on_green():
    """Asked for on 2026-12-02, after integration/lor-shared-groundwork-52 held 63
    commits that existed only locally while its milestone read done. A tree's PR
    merges on green: lore-eden's `main` requires checks. Chat turns never auto-merge."""
    config = resolve_git_automation(_workspace("lore-eden"))

    assert enabled_steps(config) == ["commit", "push"]
    assert enabled_steps(tree_chain(config)) == ["commit", "push", "open_pr", "auto_merge"]
    assert config.auto_merge is False


@pytest.mark.parametrize("slug", ["a-workspace-with-no-profile"])
def test_every_other_workspace_still_publishes_nothing(slug: str):
    """The change was scoped to loregarden, blobert, lore-eden and loremaker's commit,
    and stays that way until asked.

    A workspace falling through to `default.yaml` writes into another repository
    on this machine. Turning commit on there is a separate decision, and this is
    what makes taking it deliberate rather than incidental.
    """
    config = resolve_git_automation(_workspace(slug))

    assert enabled_steps(config) == []
    assert config.worktree is True


def _acting_turn(session, repo, title="Rename the pane editor"):
    """A workspace, a thread and a finished run, wired to the real profile.

    Slug `loregarden`, because the policy is resolved by slug and that is
    precisely what is under test.
    """
    from loregarden.models.domain import AgentRun, BaxterChatSession, RunStatus

    workspace = Workspace(slug="loregarden", name="loregarden", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)

    chat = BaxterChatSession(workspace_id=workspace.id, title=title)
    run = AgentRun(
        run_code="r1",
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.RUNNING,
    )
    session.add(chat)
    session.add(run)
    session.commit()
    session.refresh(chat)
    session.refresh(run)
    return workspace, chat, run


def test_a_chat_turns_work_is_committed_and_pushed_under_the_shipped_policy(tmp_path, isolated_db):
    """End to end on the real policy, with nothing about git automation patched.

    The sandbox tests build their own `GitAutomationConfig`, so they would still
    pass with the profile's `git:` block deleted. This one resolves the policy
    the way a live turn does, against a real remote, and asserts the branch
    actually arrives there.
    """
    from loregarden.services.branch_names import chat_session_branch
    from loregarden.services.chat_publish import publish_chat_turn
    from loregarden.services.chat_worktree import resolve_chat_execution_root
    from sqlmodel import Session
    from tests.worktree_helpers import git, make_repo

    repo = make_repo(tmp_path)
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))

    with Session(isolated_db) as session:
        workspace, chat, run = _acting_turn(session, repo)
        root = resolve_chat_execution_root(session, run, chat, workspace)
        (root / "what_the_turn_wrote.txt").write_text("real work\n")

        # `gh` is the one thing faked: the remote is a local bare repository, so
        # there is no GitHub to open a PR on. Everything up to that call is real.
        asked: list[list[str]] = []

        def fake_gh(args, cwd):
            asked.append(list(args))
            opened = args[:2] == ["pr", "create"]
            return subprocess.CompletedProcess(
                args, 0, stdout="https://github.com/o/r/pull/1\n" if opened else "", stderr=""
            )

        with mock.patch("loregarden.services.git.git_automation._gh", side_effect=fake_gh):
            outcome = publish_chat_turn(session, run.id, chat, workspace)

    assert outcome is not None
    assert outcome.automation is not None and outcome.automation.ok
    assert [step.step for step in outcome.automation.steps] == ["commit", "push", "open_pr"]
    assert outcome.automation.pr_url == "https://github.com/o/r/pull/1"
    created = [a for a in asked if a[:2] == ["pr", "create"]]
    assert len(created) == 1, asked
    assert created[0][created[0].index("--head") + 1] == chat_session_branch(chat)
    assert not [a for a in asked if a[:2] == ["pr", "merge"]], "a chat turn never auto-merges"
    assert git(root, "status", "--porcelain").stdout.strip() == ""

    branch = chat_session_branch(chat)
    assert "what_the_turn_wrote.txt" in git(root, "show", "--name-only", "--format=", "HEAD").stdout
    # The branch is on the remote, not merely committed locally.
    assert branch in git(remote, "branch", "--format=%(refname:short)").stdout
    assert (
        git(remote, "rev-parse", branch).stdout.strip()
        == git(root, "rev-parse", "HEAD").stdout.strip()
    )


def test_a_push_that_cannot_reach_a_remote_says_so_and_keeps_the_commit(tmp_path, isolated_db):
    """The failure path, which is the one an operator will actually hit.

    Commit succeeds, push does not, and the chain stops there. What matters is
    that the work is not lost — it is committed on the thread's branch — and
    that the operator is told which step failed rather than being left to
    discover an unpushed branch later.
    """
    from loregarden.services.chat_publish import publish_chat_turn
    from loregarden.services.chat_worktree import resolve_chat_execution_root
    from sqlmodel import Session
    from tests.worktree_helpers import git, make_repo

    repo = make_repo(tmp_path)  # deliberately no remote
    with Session(isolated_db) as session:
        workspace, chat, run = _acting_turn(session, repo)
        root = resolve_chat_execution_root(session, run, chat, workspace)
        (root / "what_the_turn_wrote.txt").write_text("real work\n")

        outcome = publish_chat_turn(session, run.id, chat, workspace)

    assert outcome.automation is not None
    assert not outcome.automation.ok
    assert outcome.automation.failure.step == "push"
    # The commit still happened, so the work survives the failed push.
    assert git(root, "status", "--porcelain").stdout.strip() == ""
    assert "what_the_turn_wrote.txt" in git(root, "show", "--name-only", "--format=", "HEAD").stdout

    summary = outcome.summary()
    assert "`push`" in summary
    assert "origin" in summary


def test_the_summary_for_a_commit_only_policy_does_not_claim_a_push():
    """Kept for a workspace configured to commit without pushing.

    Not loregarden's policy any more, but `summary()` still has to get this
    right: calling a local branch "published" sends a reader looking for a pull
    request that does not exist.
    """
    from pathlib import Path

    from loregarden.services.chat_publish import TurnPublishOutcome
    from loregarden.services.git.git_automation import AutomationResult, StepResult

    summary = TurnPublishOutcome(
        repo_root=Path("/tmp/tree"),
        branch="chat/rename-the-pane-editor-abcd1234",
        dirty=True,
        automation=AutomationResult(steps=[StepResult("commit", True, "msg")]),
    ).summary()

    assert "Committed to `chat/rename-the-pane-editor-abcd1234`" in summary
    assert "Not pushed" in summary
    assert "Published" not in summary


def test_loregarden_prunes_its_landed_chat_branches():
    """The switch behind the startup sweep actually being on.

    Without it `sweep_chat_branches` returns before it looks at anything, and a
    rail that pushes on every acting turn accumulates a branch per conversation
    on the remote with nothing to clear them.
    """
    config = resolve_git_automation(_workspace("loregarden"))

    assert config.prune_landed_chat_branches is True


@pytest.mark.parametrize(
    "slug", ["blobert", "lore-eden", "loremaker", "a-workspace-with-no-profile"]
)
def test_no_other_workspace_has_its_branches_pruned(slug: str):
    """Deleting refs from another repository's remote stays opt-in.

    `push` must not imply it, and neither must the default profile: these three
    are separate repositories on this machine, and a sweep that widened to them
    by inheritance would be removing branches nobody asked it to touch.
    """
    assert resolve_git_automation(_workspace(slug)).prune_landed_chat_branches is False
