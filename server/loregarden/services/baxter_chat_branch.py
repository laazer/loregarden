"""The branch a Home Baxter thread's acting turns write to, for the Changes card.

An acting turn runs in the thread's own worktree (``Worktree.chat_session_id``),
and publishing that work happens after the reply (``baxter_chat_run_service``).
The card names the branch and checkout so the operator can find the work
without reading back through the thread for the publish note.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import BaxterChatSession, Workspace, Worktree, WorktreeState
from loregarden.services.branch_landed import branch_work_has_landed
from loregarden.services.chat_publish import unpublished_commits
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UnpublishedThreadCommits:
    """Commits on a thread's branch that neither the base nor any remote holds."""

    branch: str
    commits: int


def _chat_workspace(session: Session, chat_session: BaxterChatSession) -> Workspace | None:
    """The thread's workspace row, or None when that row has since been deleted."""
    return session.get(Workspace, chat_session.workspace_id)


def _active_worktree(session: Session, chat_session: BaxterChatSession) -> Worktree | None:
    return session.exec(
        select(Worktree)
        .where(Worktree.chat_session_id == chat_session.id)
        .where(Worktree.state == WorktreeState.ACTIVE)
        .order_by(col(Worktree.created_at).desc())
    ).first()


def unpublished_thread_commits(
    session: Session, chat_session: BaxterChatSession
) -> UnpublishedThreadCommits | None:
    """What deleting this thread would leave on a branch nothing points at, or None.

    Deleting a thread removes its checkout and its row; the branch survives, but
    after that nothing in loregarden names it again. So a branch holding commits
    no remote and no base reaches is the one case worth stopping a delete to ask.
    None for a thread that never acted, has no workspace, holds nothing, or
    whose work has landed by content (a squash merge).
    """
    worktree = _active_worktree(session, chat_session)
    workspace = _chat_workspace(session, chat_session)
    if worktree is None or workspace is None or not Path(worktree.worktree_path).is_dir():
        return None
    root, base = Path(worktree.worktree_path), base_branch(workspace)
    count = unpublished_commits(root, base)
    # A squash merge lands the content without the commits, so ancestry alone
    # would ask about every thread whose PR landed the usual way. An unknown
    # count does not ask: the branch survives the delete either way, and a
    # dialog built on a guess would name a number nobody measured.
    if not count or branch_work_has_landed(root, base, worktree.branch):
        return None
    return UnpublishedThreadCommits(branch=worktree.branch, commits=count)


def _commits_ahead(repo_root: Path, base: str) -> int | None:
    """Commits on HEAD that ``base`` does not have, or None if git could not say."""
    counted = run_git(
        ["rev-list", "--count", f"{base}..HEAD"],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if counted.returncode != 0:
        logger.warning(
            "Could not count commits ahead of %s in %s: %s",
            base,
            repo_root,
            (counted.stderr or "").strip(),
        )
        return None
    return int(counted.stdout.strip() or 0)


def chat_branch_view(session: Session, chat_session: BaxterChatSession) -> dict | None:
    """The thread's active worktree and where its commits are, or None while no turn has acted.

    ``commits_ahead`` (on the branch, not on the base) and ``unpushed_commits``
    (of those, on no remote either) answer "is this chat's work published?". Each
    is None when git could not count, or the checkout or workspace is gone, so
    the card says it could not tell instead of showing a zero.
    """
    worktree = _active_worktree(session, chat_session)
    if worktree is None:
        return None
    workspace = _chat_workspace(session, chat_session)
    root = Path(worktree.worktree_path)
    readable = workspace is not None and root.is_dir()
    base = base_branch(workspace) if workspace is not None else worktree.parent_branch
    return {
        "branch": worktree.branch,
        "parent_branch": worktree.parent_branch,
        "worktree_path": worktree.worktree_path,
        "workspace_slug": workspace.slug if workspace is not None else "",
        "commits_ahead": _commits_ahead(root, base) if readable else None,
        "unpushed_commits": unpublished_commits(root, base) if readable else None,
    }
