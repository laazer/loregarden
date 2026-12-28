"""Work a driven thread started and nothing is carrying forward.

`unpushed_thread_work` sees commits no remote has. Two states sit past it,
where the thread did its part and then went quiet:

- **Pushed, not landing.** The branch is on the remote and its content is not
  in base, but no merge-queue entry is carrying it and the thread is idle. A
  PR that was never opened, never enqueued, or that the queue refused all look
  like this. On 2026-12-13 two of a Drive thread's fixes sat pushed with no PR.
- **Background work that ended with no turn.** A wait the thread registered
  was capped, timed out, or lost on a restart, and no turn has run since. The
  thread's system note says so, but a system note starts nothing.

Each is a Drive condition (`initiative_drive.drive_conditions`), so a driven
thread is woken to finish what it started instead of leaving it for a person
to find.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    BaxterChatMessage,
    BaxterChatSession,
    ChatSurface,
    Workspace,
    Worktree,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.merge_queue_enums import MERGE_QUEUE_TERMINAL_STATES
from loregarden.models.domain.merge_queue_tables import MergeQueueEntry
from loregarden.services.baxter_chat_service import latest_pending_turn
from loregarden.services.branch_landed import branch_work_has_landed
from loregarden.services.chat_wait import outstanding_for
from loregarden.services.git.git_automation_config import base_branch, resolve_git_automation
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)

#: Wait endings that start no turn. CANCELLED is left out: the operator stopped it.
_ENDED_WITHOUT_A_TURN = frozenset(
    {ChatWaitStatus.CAPPED, ChatWaitStatus.TIMED_OUT, ChatWaitStatus.INTERRUPTED}
)


@dataclass(frozen=True)
class UnlandedThreadWork:
    branch: str
    tip: str


def _busy(session: Session, thread: BaxterChatSession) -> bool:
    return (
        latest_pending_turn(session, thread.id) is not None
        or outstanding_for(session, ChatSurface.HOME, thread.id) is not None
    )


def _last_activity(session: Session, thread: BaxterChatSession) -> datetime | None:
    return session.exec(
        select(BaxterChatMessage.created_at)
        .where(BaxterChatMessage.session_id == thread.id)
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()


def _thread_branches(session: Session, thread: BaxterChatSession) -> list[str]:
    rows = session.exec(
        select(Worktree.branch).where(Worktree.chat_session_id == thread.id).distinct()
    ).all()
    return sorted(branch for branch in rows if branch)


def _remote_tip(repo_root: Path, branch: str) -> str | None:
    """The branch's commit on a remote, "" when no remote has it, None when git failed."""
    listed = run_git(
        ["for-each-ref", "--format=%(objectname)", f"refs/remotes/*/{branch}"],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        logger.warning(
            "Could not read the remote tip of %s in %s: %s",
            branch,
            repo_root,
            (listed.stderr or "").strip(),
        )
        return None
    tips = listed.stdout.split()
    return tips[0] if tips else ""


def _landing(session: Session, branch: str) -> bool:
    entry = session.exec(
        select(MergeQueueEntry.id).where(
            or_(MergeQueueEntry.source_branch == branch, MergeQueueEntry.pr_head_branch == branch),
            col(MergeQueueEntry.state).not_in(MERGE_QUEUE_TERMINAL_STATES),
        )
    ).first()
    return entry is not None


def _landed(repo_root: Path, base: str, tip: str) -> bool:
    """`branch_work_has_landed` against the base or its remote copy, whichever has it."""
    return any(
        branch_work_has_landed(repo_root, ref, tip) for ref in (f"refs/remotes/origin/{base}", base)
    )


def unlanded_thread_work(
    session: Session, thread: BaxterChatSession, now: datetime, quiet_for: timedelta
) -> UnlandedThreadWork | None:
    """A pushed thread branch whose content is not in base and that nothing is landing.

    None while the thread is busy or spoke within ``quiet_for`` (it may still be
    opening the PR), when the workspace does not push (then "not landed" is the
    policy), and for a branch the merge queue is carrying. Git runs last: the
    cheap answers rule out most ticks first.
    """
    workspace = session.get(Workspace, thread.workspace_id)
    if workspace is None or not resolve_git_automation(workspace).push or _busy(session, thread):
        return None
    last = _last_activity(session, thread)
    if last is None or now - as_utc(last) < quiet_for:
        return None
    repo_root, base = resolve_workspace_root(workspace), base_branch(workspace)
    for branch in _thread_branches(session, thread):
        if _landing(session, branch):
            continue
        tip = _remote_tip(repo_root, branch)
        if tip and not _landed(repo_root, base, tip):
            return UnlandedThreadWork(branch=branch, tip=tip)
    return None


def abandoned_wait(session: Session, thread: BaxterChatSession) -> ChatWait | None:
    """The thread's latest wait, when it ended without a turn and none has run since."""
    wait = session.exec(
        select(ChatWait)
        .where(ChatWait.surface == ChatSurface.HOME, ChatWait.thread_key == thread.id)
        .order_by(col(ChatWait.registered_at).desc())
        .limit(1)
    ).first()
    if wait is None or wait.status not in _ENDED_WITHOUT_A_TURN:
        return None
    later_turn = session.exec(
        select(BaxterChatMessage.id).where(
            BaxterChatMessage.session_id == thread.id,
            BaxterChatMessage.role == "assistant",
            col(BaxterChatMessage.created_at) > wait.registered_at,
        )
    ).first()
    return None if later_turn else wait
