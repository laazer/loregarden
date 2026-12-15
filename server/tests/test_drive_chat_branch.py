"""A Drive chat cuts its worktree on `drive/<initiative>-<id>`, and old `chat/` trees keep theirs.

Every Drive chat opens with "Drive this initiative to done", so naming its
branch from the opening line gave every one of them the same
`chat/drive-this-initiative-to-done-<id>`. The name is minted once, when the
thread's worktree is cut; after that every reader goes through
`worktrees.branch` (or the checkout's HEAD), so a thread already on a `chat/`
branch has to keep resolving to it.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import (
    BaxterChatScope,
    BaxterChatSession,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services.baxter_chat_branch import chat_branch_view
from loregarden.services.git.git_automation import subject_for_chat_session
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session
from tests.worktree_helpers import git, head_branch, make_repo, make_run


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


@pytest.fixture(name="drive_chat")
def drive_chat_fixture(session, workspace):
    initiative = Ticket(
        external_id="init-pre-tinkercg-3",
        work_item_type=WorkItemType.INITIATIVE,
        title="Pre-TinkerCG: make loregarden safe to run",
        workspace_id=None,
    )
    session.add(initiative)
    session.commit()
    chat = BaxterChatSession(
        workspace_id=workspace.id,
        scope=BaxterChatScope.GLOBAL,
        initiative_id=initiative.id,
        title="Drive this initiative to done",
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def _run(session, workspace, code="r1"):
    return make_run(session, workspace, None, code, agent_id="triage")


def test_a_drive_chat_cuts_its_tree_on_a_branch_named_for_its_initiative(
    session, workspace, drive_chat, repo
):
    service = WorktreeService(session, repo_path=str(repo))

    tree = service.get_or_create_for_chat_session(drive_chat, _run(session, workspace).id)

    expected = f"drive/init-pre-tinkercg-3-{drive_chat.id[:8]}"
    assert tree is not None
    assert tree.branch == expected
    assert head_branch(tree.worktree_path) == expected


def test_a_drive_chat_already_on_a_chat_branch_keeps_it(session, workspace, drive_chat, repo):
    """The legacy name still resolves: the tree is handed back and every reader names it."""
    legacy = f"chat/drive-this-initiative-to-done-{drive_chat.id[:8]}"
    service = WorktreeService(session, repo_path=str(repo))
    tree = service.get_or_create_for_chat_session(drive_chat, _run(session, workspace, "r1").id)
    git(tree.worktree_path, "checkout", "-q", "-b", legacy)
    tree.branch = legacy
    session.add(tree)
    session.commit()

    again = service.get_or_create_for_chat_session(drive_chat, _run(session, workspace, "r2").id)
    run = _run(session, workspace, "r3")
    run.worktree_id = again.id
    session.add(run)
    session.commit()

    assert again.id == tree.id
    assert again.branch == legacy
    assert chat_branch_view(session, drive_chat)["branch"] == legacy
    assert subject_for_chat_session(session, run, drive_chat).branch == legacy


def test_a_drive_chat_with_no_tree_yet_publishes_under_its_drive_name(
    session, workspace, drive_chat
):
    run = _run(session, workspace)

    subject = subject_for_chat_session(session, run, drive_chat)

    assert subject.branch == f"drive/init-pre-tinkercg-3-{drive_chat.id[:8]}"
