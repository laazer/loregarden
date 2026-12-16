"""A chat thread's checkout the base moved past (lg-carry-product-3368).

The other half of `test_stale_ticket_checkouts`: there the branch moved out from
under the tree, here nothing moves at all. `follow_main` advances the dev
server's own checkout and says so ("for the server's own checkout only"); a chat
worktree is cut at whatever branch the first turn needed and is never advanced
again, so once that branch lands the tree is permanently behind and the gap grows
with every migration that lands after it. The measured instance:
`chat-chat-drive-this-initiative-to-do-ba672d04` parked on a branch merged as
#1416 and deleted on origin, with two later migrations applied to the live
database, which refused every control-plane read from that tree.

What it must NOT match is a tree carrying commits the base lacks — the thread's
own work, mid-change. A detector that cannot tell the two apart resets a
conversation's edits away, which is why the repair is `merge --ff-only`: git
itself refuses unless the base tip already contains HEAD.

The invariant is found by its ticket rather than the name of its constant, so
these tests say nothing about spelling and everything about behaviour.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatSession,
    InvariantReentry,
    RunStatus,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo

TICKET = "lg-carry-product-3368"
CHAT_BRANCH = "chat/thread-1"

INVARIANT = next((inv for inv in INVARIANTS if inv.ticket == TICKET), None)


@pytest.fixture(autouse=True)
def _registered():
    """Fails rather than skips: a skipped criterion reads exactly like a met one."""
    assert INVARIANT is not None, (
        f"no invariant in INVARIANTS names {TICKET}. Register the detector in "
        "services/stale_chat_checkouts.py, the Invariant in services/worktree_invariants.py, "
        "and list it in services/invariant_registry.py"
    )


@pytest.fixture(name="session")
def session_fixture(client, isolated_db):
    """Seeded (via `client`): a reported re-entry files a bug, which needs a template."""
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="chatdrift", name="chatdrift", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _sha(where: Path, ref: str) -> str:
    return git(where, "rev-parse", ref).stdout.strip()


def _chat_row(session, workspace, *, path: Path, branch: str = CHAT_BRANCH) -> Worktree:
    chat = BaxterChatSession(workspace_id=workspace.id, title="drive this initiative")
    session.add(chat)
    session.commit()
    session.refresh(chat)
    run = AgentRun(
        run_code="r-chat",
        workspace_id=workspace.id,
        agent_id="baxter",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    row = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        chat_session_id=chat.id,
        worktree_path=str(path),
        branch=branch,
        state=WorktreeState.ACTIVE,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _chat_tree(repo: Path, tmp_path: Path, *, behind: int = 1) -> Path:
    """A chat checkout cut at main, which main then moves past without it."""
    tree = tmp_path / "chat-tree"
    git(repo, "worktree", "add", "-q", "--force", "-b", CHAT_BRANCH, str(tree), "main")
    for step in range(behind):
        (repo / f"landed_{step}.txt").write_text(f"landed later, step {step}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"landed {step}")
    return tree


def _detected(session) -> list[str]:
    return [violation.subject_id for violation in INVARIANT.detect(session)]


# --- the state ----------------------------------------------------------------------------


def test_a_clean_chat_tree_behind_its_base_is_detected(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=2)
    row = _chat_row(session, workspace, path=tree)

    found = INVARIANT.detect(session)

    assert [v.subject_id for v in found] == [row.id]
    assert str(tree) in found[0].detail
    assert "2 commit(s) behind" in found[0].detail


def test_a_tree_level_with_its_base_is_not_in_the_state(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=0)
    _chat_row(session, workspace, path=tree)

    assert _detected(session) == []


def test_a_tree_holding_work_the_base_lacks_is_never_touched(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=1)
    (tree / "the_thread_wrote_this.txt").write_text("mid-change\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "the thread's own work")
    row = _chat_row(session, workspace, path=tree)
    before = _sha(tree, "HEAD")

    assert _detected(session) == []
    assert INVARIANT.repair(session, []) == 0
    assert _sha(tree, "HEAD") == before
    assert row.id not in _detected(session)


def test_a_dirty_tree_is_left_for_its_thread_to_decide(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=1)
    (tree / "uncommitted.txt").write_text("a turn is mid-edit\n")
    _chat_row(session, workspace, path=tree)

    assert _detected(session) == []


def test_a_ticket_tree_behind_the_base_is_not_this_invariants(session, workspace, repo, tmp_path):
    """A ticket branch sits behind its base between refreshes on purpose."""
    tree = _chat_tree(repo, tmp_path, behind=1)
    row = _chat_row(session, workspace, path=tree)
    row.chat_session_id = None
    session.add(row)
    session.commit()

    assert _detected(session) == []


# --- the repair ---------------------------------------------------------------------------


def test_the_repair_fast_forwards_the_tree_onto_the_base(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=2)
    _chat_row(session, workspace, path=tree)
    base_tip = _sha(repo, "main")

    repaired = INVARIANT.repair(session, INVARIANT.detect(session))

    assert repaired == 1
    assert _sha(tree, "HEAD") == base_tip
    assert (tree / "landed_1.txt").exists()
    assert _detected(session) == []


# --- the prevention -------------------------------------------------------------------------


def test_a_reused_chat_tree_is_fast_forwarded_before_the_turn_runs(
    session, workspace, repo, tmp_path
):
    """The guard at the writer: handing a thread's tree back advances it first."""
    tree = _chat_tree(repo, tmp_path, behind=3)
    row = _chat_row(session, workspace, path=tree)
    chat = session.get(BaxterChatSession, row.chat_session_id)
    base_tip = _sha(repo, "main")

    service = WorktreeService(session, repo_path=str(repo))
    handed = service.get_or_create_for_chat_session(chat, row.agent_run_id, parent_branch="main")

    assert handed is not None
    assert handed.id == row.id, "the thread keeps its tree; it is advanced, not replaced"
    assert _sha(tree, "HEAD") == base_tip


def test_the_guard_keeps_a_threads_own_commits(session, workspace, repo, tmp_path):
    tree = _chat_tree(repo, tmp_path, behind=1)
    (tree / "the_thread_wrote_this.txt").write_text("mid-change\n")
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", "the thread's own work")
    row = _chat_row(session, workspace, path=tree)
    chat = session.get(BaxterChatSession, row.chat_session_id)
    before = _sha(tree, "HEAD")

    service = WorktreeService(session, repo_path=str(repo))
    service.get_or_create_for_chat_session(chat, row.agent_run_id, parent_branch="main")

    assert _sha(tree, "HEAD") == before
    assert (tree / "the_thread_wrote_this.txt").exists()


# --- the contract ---------------------------------------------------------------------------


def test_the_invariant_is_scheduled_and_carries_its_contract():
    step = next((s for s in PERIODIC_STEPS if s.invariant is INVARIANT), None)
    assert step is not None, "an invariant nobody schedules repairs nothing"
    assert INVARIANT.reentry is InvariantReentry.DEFECT
    assert INVARIANT.prevented_by.startswith("server/tests/test_stale_chat_checkouts.py::")
