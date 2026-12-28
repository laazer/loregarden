"""Drive wakes a thread whose own work stalled: commits never pushed, or a failed turn.

A Drive thread committed three fixes, its publish failed, and the commits sat
on its branch for hours: Drive watched the initiative's tickets, which were
moving, and never the thread's own work. `unpushed_thread_work` is what it now
asks, against a real thread worktree.
"""

from __future__ import annotations

import json
import logging
import subprocess

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    DriveTrigger,
    InitiativeDriveWake,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.merge_queue_enums import MergeQueueState
from loregarden.models.domain.merge_queue_tables import MergeQueueEntry
from loregarden.services import chat_publish, initiative_drive
from loregarden.services.baxter_chat_run_service import CANCELLED_TURN_MESSAGE
from loregarden.services.chat_publish import UnpushedThreadWork, unpushed_thread_work
from loregarden.services.chat_worktree import resolve_chat_execution_root
from loregarden.services.initiative_drive import DriveTick, run_drive, set_drive
from loregarden.services.orchestration_profile import GitAutomationConfig
from sqlmodel import Session, select
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    _initiative,
    _item,
    _milestone,
    queue_fixture,
    workspaces_fixture,
)
from tests.worktree_helpers import git, make_repo

PUSHES = GitAutomationConfig(commit=True, push=True)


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


@pytest.fixture(name="chat")
def chat_fixture(session, workspace):
    chat = BaxterChatSession(workspace_id=workspace.id, title="Drive it")
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def _turn_that_committed(session, workspace, chat) -> AgentRun:
    """A finished turn whose agent committed in the thread's own tree."""
    run = AgentRun(
        run_code="r1",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    (root / "fix.py").write_text("x = 1\n")
    git(root, "add", "fix.py")
    git(root, "commit", "-qm", "the thread's fix")
    session.add(
        BaxterChatMessage(
            session_id=chat.id, role="assistant", content="Fixed.", status="complete", run_id=run.id
        )
    )
    session.commit()
    return run


def test_a_thread_commit_no_remote_has_is_unpushed_work(session, workspace, chat, monkeypatch):
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    _turn_that_committed(session, workspace, chat)

    work = unpushed_thread_work(session, chat)

    assert work is not None
    assert work.commits == 1
    assert work.branch


def test_a_pushed_thread_has_no_unpushed_work(session, workspace, chat, tmp_path, monkeypatch):
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    repo = workspace.repo_path
    git(repo, "remote", "add", "origin", str(remote))
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    git(root, "push", "-q", "origin", "HEAD")
    git(repo, "fetch", "-q", "origin")

    assert unpushed_thread_work(session, chat) is None


def test_a_head_the_queue_merged_is_not_unpushed_work(session, workspace, chat, monkeypatch):
    """The queue squashes and the source branch is deleted, so the head is nowhere."""
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    session.add(
        MergeQueueEntry(
            workspace_id=workspace.id,
            pr_number=7,
            head_sha=head,
            position=1,
            state=MergeQueueState.MERGED,
        )
    )
    session.commit()

    assert unpushed_thread_work(session, chat) is None


def _queue_carrying_head(session, workspace, root, state: MergeQueueState) -> None:
    session.add(
        MergeQueueEntry(
            workspace_id=workspace.id,
            pr_number=7,
            head_sha=git(root, "rev-parse", "HEAD").stdout.strip(),
            position=1,
            state=state,
        )
    )
    session.commit()


@pytest.mark.parametrize("state", [MergeQueueState.FAILED, MergeQueueState.WITHDRAWN])
def test_a_head_the_queue_gave_up_on_is_still_unpushed_work(
    session, workspace, chat, monkeypatch, state
):
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    _queue_carrying_head(session, workspace, root, state)

    work = unpushed_thread_work(session, chat)

    assert work is not None and work.commits == 1


@pytest.mark.parametrize(
    "state", [MergeQueueState.QUEUED, MergeQueueState.STAGING, MergeQueueState.TESTING]
)
def test_a_head_the_queue_is_landing_is_not_unpushed_work(
    session, workspace, chat, monkeypatch, state
):
    """While it stages, the queue pushes its own cut to the PR branch, so the head
    leaves every remote ref. It was pushed, and the queue is landing it."""
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    _queue_carrying_head(session, workspace, root, state)

    assert unpushed_thread_work(session, chat) is None


def test_a_turn_whose_head_the_queue_is_landing_publishes_nothing(
    session, workspace, chat, monkeypatch
):
    """PR #1455, 2026-12-16: the publisher pushed the thread's tip over the commit
    the queue was testing, was refused as non-fast-forward, and posted a failure."""
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)

    def _must_not_publish(*_args, **_kwargs):
        raise AssertionError("published a head the merge queue is landing")

    monkeypatch.setattr(chat_publish, "publish_run", _must_not_publish)
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    _queue_carrying_head(session, workspace, root, MergeQueueState.TESTING)

    outcome = chat_publish.publish_chat_turn(session, run.id, chat, workspace)

    assert outcome is not None
    assert outcome.automation is None
    assert outcome.dirty is False


def test_a_dirty_tree_still_publishes_while_its_head_is_queued(
    session, workspace, chat, monkeypatch
):
    """Uncommitted work is not what the queue carries; it still goes through the chain."""
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    called = []
    monkeypatch.setattr(
        chat_publish,
        "publish_run",
        lambda *_args, **_kwargs: called.append(True) or chat_publish.AutomationResult(),
    )
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    _queue_carrying_head(session, workspace, root, MergeQueueState.TESTING)
    (root / "more.py").write_text("y = 2\n")

    chat_publish.publish_chat_turn(session, run.id, chat, workspace)

    assert called == [True]


def test_the_branch_named_is_the_one_the_commits_are_on(session, workspace, chat, monkeypatch):
    """The count comes from HEAD, so the label must too."""
    monkeypatch.setattr(chat_publish, "resolve_git_automation", lambda _ws: PUSHES)
    run = _turn_that_committed(session, workspace, chat)
    root = resolve_chat_execution_root(session, run, chat, workspace)
    git(root, "checkout", "-q", "-b", "fix/elsewhere")

    work = unpushed_thread_work(session, chat)

    assert work is not None
    assert work.branch == "fix/elsewhere"


def test_a_workspace_that_does_not_push_is_not_a_stall(session, workspace, chat, monkeypatch):
    monkeypatch.setattr(
        chat_publish, "resolve_git_automation", lambda _ws: GitAutomationConfig(commit=True)
    )
    _turn_that_committed(session, workspace, chat)

    assert unpushed_thread_work(session, chat) is None


def test_unpushed_thread_work_wakes_the_drive_thread_once(db_session, workspaces, monkeypatch):
    here, _ = workspaces
    initiative: Ticket = _initiative(db_session)
    _item(db_session, here, _milestone(db_session, here, "M", initiative), "ready-1")
    thread = BaxterChatSession(
        workspace_id=here.id, scope=BaxterChatScope.GLOBAL, initiative_id=initiative.id, title="D"
    )
    db_session.add(thread)
    db_session.commit()
    work = UnpushedThreadWork(branch="chat/drive-it", commits=3)
    monkeypatch.setattr(initiative_drive, "unpushed_thread_work", lambda _s, _t: work)
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = db_session.exec(
        select(InitiativeDriveWake).where(InitiativeDriveWake.initiative_id == initiative.id)
    ).all()
    assert wake.trigger is DriveTrigger.THREAD_UNPUSHED
    assert (
        "3 commits on `chat/drive-it` were never pushed"
        in json.loads(wake.conditions_json)[0]["label"]
    )
    assert run_drive(db_session, initiative.id) is not DriveTick.WOKE


def _driven_thread(db_session, workspaces) -> tuple[Ticket, BaxterChatSession]:
    here, _ = workspaces
    initiative: Ticket = _initiative(db_session)
    _item(db_session, here, _milestone(db_session, here, "M", initiative), "ready-1")
    thread = BaxterChatSession(
        workspace_id=here.id, scope=BaxterChatScope.GLOBAL, initiative_id=initiative.id, title="D"
    )
    db_session.add(thread)
    db_session.commit()
    set_drive(db_session, initiative.id, enabled=True)
    return initiative, thread


def _reply(db_session, thread: BaxterChatSession, content: str, status: str) -> None:
    db_session.add(
        BaxterChatMessage(session_id=thread.id, role="assistant", content=content, status=status)
    )
    db_session.commit()


def test_a_failed_turn_on_the_thread_wakes_it(db_session, workspaces):
    """A turn that died on a restart, then on its checkout being removed, left a
    driven thread quiet for hours: nothing else would run it again."""
    initiative, thread = _driven_thread(db_session, workspaces)
    _reply(db_session, thread, 'Baxter unavailable: Path "/gone" does not exist', "failed")

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = db_session.exec(
        select(InitiativeDriveWake).where(InitiativeDriveWake.initiative_id == initiative.id)
    ).all()
    assert wake.trigger is DriveTrigger.TURN_FAILED
    label = json.loads(wake.conditions_json)[0]["label"]
    assert (
        label == 'This thread\'s last turn failed: Baxter unavailable: Path "/gone" does not exist'
    )


def test_a_turn_the_operator_stopped_does_not_wake_the_thread(db_session, workspaces):
    initiative, thread = _driven_thread(db_session, workspaces)
    _reply(db_session, thread, CANCELLED_TURN_MESSAGE, "failed")

    assert run_drive(db_session, initiative.id) is DriveTick.QUIET


def test_a_failed_turn_followed_by_a_good_one_is_settled(db_session, workspaces):
    initiative, thread = _driven_thread(db_session, workspaces)
    _reply(db_session, thread, "Baxter unavailable: Agent run failed", "failed")
    _reply(db_session, thread, "Done.", "complete")

    assert run_drive(db_session, initiative.id) is DriveTick.QUIET


def test_a_commit_the_base_already_carries_under_another_sha_is_not_unpushed(tmp_path):
    """The queue squashes the branch and deletes it, so the landed commit is
    reachable from nothing: counting reachability woke Drive to publish work
    already on main, and asking the queue for an identical head missed a
    landing whose sha the squash changed."""
    repo = make_repo(tmp_path, "landed")
    git(repo, "checkout", "-q", "-b", "fix/x")
    (repo / "fix.txt").write_text("fixed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fix the thing")
    # main lands the same patch as its own commit, as a squash merge does.
    git(repo, "checkout", "-q", "main")
    (repo / "fix.txt").write_text("fixed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "fix the thing (#1354)")
    git(repo, "checkout", "-q", "fix/x")

    assert chat_publish.unpublished_commits(repo, "main") == 0


def test_a_commit_the_base_does_not_carry_is_still_unpushed(tmp_path):
    repo = make_repo(tmp_path, "pending")
    git(repo, "checkout", "-q", "-b", "fix/y")
    (repo / "other.txt").write_text("other\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "other work")

    assert chat_publish.unpublished_commits(repo, "main") == 1


def _counting_git(monkeypatch, *, refuse: str = "") -> list[str]:
    """Record each git subcommand unpublished_commits runs; fail the one named."""
    real, ran = chat_publish.run_git, []

    def run(args, **kwargs):
        ran.append(args[0])
        if args[0] == refuse:
            return subprocess.CompletedProcess(args, 128, "", f"fatal: {refuse} refused")
        return real(args, **kwargs)

    monkeypatch.setattr(chat_publish, "run_git", run)
    return ran


def test_an_unknown_base_is_an_unknown_count(tmp_path, caplog):
    repo = make_repo(tmp_path, "nobase")

    with caplog.at_level(logging.WARNING):
        assert chat_publish.unpublished_commits(repo, "no-such-base") is None

    assert "count unpublished commits against no-such-base" in caplog.text


def test_a_head_on_its_base_is_zero_without_comparing_patches(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, "onbase")
    ran = _counting_git(monkeypatch)

    assert chat_publish.unpublished_commits(repo, "main") == 0
    assert ran == ["rev-list"]


def test_patches_git_cannot_compare_are_an_unknown_count(tmp_path, monkeypatch, caplog):
    repo = make_repo(tmp_path, "nocherry")
    git(repo, "checkout", "-q", "-b", "fix/z")
    (repo / "z.txt").write_text("z\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "z work")
    ran = _counting_git(monkeypatch, refuse="cherry")

    with caplog.at_level(logging.WARNING):
        assert chat_publish.unpublished_commits(repo, "main") is None

    assert ran == ["rev-list", "cherry"]
    assert "compare HEAD's patches against main" in caplog.text
