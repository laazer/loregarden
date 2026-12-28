"""Drive wakes a thread whose work stopped short: pushed but not landing, or a wait that ended.

On 2026-12-13 a Drive thread's two fixes sat pushed with no PR, and its last
background push was capped with no turn after it. `unpushed_thread_work` saw
neither: the commits were on the remote, and nothing else looked.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    ChatSurface,
    DriveTrigger,
    InitiativeDriveWake,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.merge_queue_enums import MergeQueueState
from loregarden.models.domain.merge_queue_tables import MergeQueueEntry
from loregarden.services import drive_thread_work, initiative_drive
from loregarden.services.chat_worktree import resolve_chat_execution_root
from loregarden.services.drive_thread_work import (
    UnlandedThreadWork,
    abandoned_wait,
    unlanded_thread_work,
)
from loregarden.services.initiative_drive import DriveTick, run_drive
from loregarden.services.orchestration_profile import GitAutomationConfig
from sqlmodel import Session, select
from tests.test_drive_thread_unpushed import _driven_thread
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    queue_fixture,
    workspaces_fixture,
)
from tests.worktree_helpers import git, make_repo

PUSHES = GitAutomationConfig(commit=True, push=True)
QUIET_FOR = timedelta(hours=1)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path, monkeypatch):
    monkeypatch.setattr(drive_thread_work, "resolve_git_automation", lambda _ws: PUSHES)
    repo = make_repo(tmp_path)
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "origin", "main")
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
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


def _run(session: Session, workspace: Workspace, code: str) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _reply(session: Session, chat: BaxterChatSession, *, ago: timedelta) -> None:
    session.add(
        BaxterChatMessage(
            session_id=chat.id,
            role="assistant",
            content="Pushed.",
            status="complete",
            created_at=utcnow() - ago,
        )
    )
    session.commit()


def _pushed_fix(session: Session, workspace: Workspace, chat: BaxterChatSession) -> str:
    """A turn committed a fix in the thread's tree and pushed it; returns the branch."""
    root = resolve_chat_execution_root(session, _run(session, workspace, "r1"), chat, workspace)
    (root / "fix.py").write_text("x = 1\n")
    git(root, "add", "fix.py")
    git(root, "commit", "-qm", "the thread's fix")
    git(root, "push", "-q", "origin", "HEAD")
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(workspace.repo_path, "fetch", "-q", "origin")
    _reply(session, chat, ago=timedelta(hours=2))
    return branch


def test_pushed_work_not_on_main_and_not_landing_is_unlanded(session, workspace, chat):
    branch = _pushed_fix(session, workspace, chat)

    work = unlanded_thread_work(session, chat, utcnow(), QUIET_FOR)

    assert work is not None
    assert work.branch == branch


def test_work_squashed_onto_main_has_landed(session, workspace, chat):
    """A squash merge lands the content without the commits; that is landed."""
    _pushed_fix(session, workspace, chat)
    repo = Path(workspace.repo_path)
    (repo / "fix.py").write_text("x = 1\n")
    git(repo, "add", "fix.py")
    git(repo, "commit", "-qm", "the thread's fix (#1)")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")

    assert unlanded_thread_work(session, chat, utcnow(), QUIET_FOR) is None


def test_work_the_merge_queue_is_carrying_is_not_stranded(session, workspace, chat):
    branch = _pushed_fix(session, workspace, chat)
    session.add(
        MergeQueueEntry(
            workspace_id=workspace.id,
            pr_number=7,
            pr_head_branch=branch,
            head_sha="abc",
            position=1,
            state=MergeQueueState.TESTING,
        )
    )
    session.commit()

    assert unlanded_thread_work(session, chat, utcnow(), QUIET_FOR) is None


def test_a_thread_that_spoke_recently_may_still_be_opening_the_pr(session, workspace, chat):
    _pushed_fix(session, workspace, chat)
    _reply(session, chat, ago=timedelta(minutes=5))

    assert unlanded_thread_work(session, chat, utcnow(), QUIET_FOR) is None


def _wait(
    session: Session, workspace: Workspace, chat: BaxterChatSession, status: ChatWaitStatus
) -> ChatWait:
    wait = ChatWait(
        surface=ChatSurface.HOME,
        thread_key=chat.id,
        origin_run_id=_run(session, workspace, f"w-{status}").id,
        pid=1,
        pid_identity="stamp",
        command="git push -u origin HEAD",
        log_path="/tmp/push.log",
        registered_at=utcnow() - timedelta(minutes=30),
        deadline=utcnow() + timedelta(hours=1),
        status=status,
    )
    session.add(wait)
    session.commit()
    return wait


@pytest.mark.parametrize(
    "status", [ChatWaitStatus.CAPPED, ChatWaitStatus.TIMED_OUT, ChatWaitStatus.INTERRUPTED]
)
def test_a_wait_that_ended_with_no_turn_since_is_abandoned(session, workspace, chat, status):
    wait = _wait(session, workspace, chat, status)

    assert abandoned_wait(session, chat) == wait


def test_a_wait_followed_by_a_turn_is_picked_up(session, workspace, chat):
    _wait(session, workspace, chat, ChatWaitStatus.CAPPED)
    _reply(session, chat, ago=timedelta(minutes=1))

    assert abandoned_wait(session, chat) is None


@pytest.mark.parametrize("status", [ChatWaitStatus.CANCELLED, ChatWaitStatus.CONTINUED])
def test_a_wait_stopped_on_purpose_or_continued_is_not_abandoned(session, workspace, chat, status):
    _wait(session, workspace, chat, status)

    assert abandoned_wait(session, chat) is None


def _wakes(db_session, initiative: Ticket) -> list[InitiativeDriveWake]:
    return list(
        db_session.exec(
            select(InitiativeDriveWake).where(InitiativeDriveWake.initiative_id == initiative.id)
        ).all()
    )


def test_unlanded_thread_work_wakes_the_drive_thread_once(db_session, workspaces, monkeypatch):
    initiative, _ = _driven_thread(db_session, workspaces)
    work = UnlandedThreadWork(branch="chat/drive-it", tip="6baee0d0e")
    monkeypatch.setattr(initiative_drive, "unlanded_thread_work", lambda *_args: work)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.THREAD_UNLANDED
    assert (
        json.loads(wake.conditions_json)[0]["label"]
        == "This thread's work on `chat/drive-it` is pushed but not on main, "
        "and nothing is landing it"
    )
    assert run_drive(db_session, initiative.id) is not DriveTick.WOKE


def test_an_abandoned_wait_wakes_the_drive_thread(db_session, workspaces):
    initiative, thread = _driven_thread(db_session, workspaces)
    here, _ = workspaces
    wait = _wait(db_session, here, thread, ChatWaitStatus.CAPPED)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.WAIT_ABANDONED
    condition = json.loads(wake.conditions_json)[0]
    assert condition["key"] == f"wait_abandoned:{wait.id}"
    assert (
        condition["label"]
        == "Background work `git push -u origin HEAD` ended (capped) and no turn picked it up"
    )
