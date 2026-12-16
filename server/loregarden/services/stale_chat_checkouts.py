"""A chat thread's checkout left behind by main, rather than by its own branch.

`stale_ticket_checkouts` answers the other half of the same question: a checkout
whose *own* branch moved out from under it. This is the drift nothing moves at
all. `follow_main` keeps the dev server's checkout on the base "for the server's
own checkout only"; a chat worktree is cut at whatever branch the turn needed and
is never advanced again, so once that branch lands the tree is permanently behind
and the gap grows with every migration that lands after it.

Measured on lg-carry-product-3368: the chat worktree
`chat-chat-drive-this-initiative-to-do-ba672d04` sat at 0446bb6203, a branch
merged as #1416 and deleted on origin, while the live database had two later
migrations applied. Every control-plane read from that tree was refused on a
build older than the database, and the refusal named no checkout — a reader
cannot tell whether the stale build is the server, the CLI build, or the tree the
turn is running in.

The state: a live chat worktree, clean, holding NOTHING the base does not
already have, whose HEAD is a strict ancestor of the base tip. "Nothing of its
own" is what separates it from a thread mid-change: a tree carrying commits the
base lacks is the thread's work, and is never moved.

The repair is a fast-forward (`merge --ff-only`), which by construction cannot
lose a commit: it refuses unless the base tip is a descendant of HEAD.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Workspace, Worktree, WorktreeState
from loregarden.services.directory_release import present_or_not_judged
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StaleChatCheckout:
    """One chat thread's checkout the base moved past, and where to bring it."""

    row: Worktree
    #: The base branch the thread was cut from, as the workspace profile names it.
    base: str
    #: Where the checkout is now: a strict ancestor of `base_tip`.
    head: str
    #: Where the base is now.
    base_tip: str
    #: How many commits of the base the checkout is missing, for the finding's words.
    behind: int


def _git(cwd: Path, *args: str):
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


def _count(cwd: Path, revs: str) -> int | None:
    counted = _git(cwd, "rev-list", "--count", revs)
    if counted.returncode != 0:
        return None
    return int(counted.stdout.strip() or 0)


def _base_tip(checkout: Path, base: str) -> str | None:
    """Where the base is, as this checkout can see it.

    `origin/<base>` first: a workspace checkout's local base branch is only as
    current as the last fetch of it, and the build a stale tree is measured
    against is the one the remote base carries. A repository with no remote —
    every throwaway one, and a workspace that was never pushed — falls back to
    the local branch rather than going unjudged.
    """
    for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}"):
        found = _git(checkout, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
    return None


def _behind_its_base(checkout: Path, row: Worktree, base: str) -> StaleChatCheckout | None:
    """``row``'s checkout as a `StaleChatCheckout`, or None when it is not in the state."""
    head = _git(checkout, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head.returncode != 0:
        return None
    tip_sha = _base_tip(checkout, base)
    if tip_sha is None:
        # No base ref to compare against: nothing here can say the tree is
        # behind, and guessing would move it blind.
        return None
    head_sha = head.stdout.strip()
    if head_sha == tip_sha:
        return None
    # loregarden links its own files into a ticket tree; they are not the
    # thread's uncommitted work, and counting them would park every tree.
    dirty = _git(checkout, "status", "--porcelain", *excluding_own_files(checkout))
    if dirty.returncode != 0 or dirty.stdout.strip():
        # The thread has uncommitted work in the tree. Moving it is the thread's
        # call, not a reconciliation pass's.
        return None
    ahead = _count(checkout, f"{tip_sha}..{head_sha}")
    behind = _count(checkout, f"{head_sha}..{tip_sha}")
    if ahead is None or behind is None:
        logger.warning(
            "Could not compare %s with origin/%s; worktree %s is not judged this pass",
            checkout,
            base,
            row.id,
        )
        return None
    if ahead or not behind:
        # Commits the base does not have: the thread's own work, never moved.
        return None
    return StaleChatCheckout(row=row, base=base, head=head_sha, base_tip=tip_sha, behind=behind)


def stale_chat_checkouts(session: Session) -> list[StaleChatCheckout]:
    """Every live chat worktree whose checkout the base has moved past.

    Chat rows only: a ticket's tree is cut per stage and released when the ticket
    finishes, and a ticket branch deliberately sits behind its base between
    refreshes. A thread's tree outlives every turn in the conversation, which is
    what makes the drift unbounded.
    """
    rows = session.exec(
        select(Worktree)
        .where(
            col(Worktree.worktree_path) != "",
            col(Worktree.chat_session_id).is_not(None),
            col(Worktree.state) == WorktreeState.ACTIVE,
            col(Worktree.cleaned_at).is_(None),
        )
        .order_by(Worktree.id)
    ).all()
    found: list[StaleChatCheckout] = []
    for row in rows:
        if not present_or_not_judged(row.worktree_path, about=f"Worktree {row.id}"):
            continue
        workspace = session.get(Workspace, row.workspace_id)
        if workspace is None:
            logger.warning(
                "Worktree %s names workspace %s, which no row answers; not judged this pass",
                row.id,
                row.workspace_id,
            )
            continue
        resolve_workspace_root(workspace)
        stale = _behind_its_base(Path(row.worktree_path), row, base_branch(workspace))
        if stale is not None:
            found.append(stale)
    return found


def advance_chat_checkout(stale: StaleChatCheckout) -> str:
    """Fast-forward one chat checkout onto its base. Returns '' or why it did not.

    `--ff-only` is the whole safety argument: git refuses the merge unless the
    base tip already contains HEAD, so a tree that gained a commit between detect
    and repair keeps it instead of being overwritten.
    """
    checkout = Path(stale.row.worktree_path)
    merged = _git(checkout, "merge", "--ff-only", stale.base_tip)
    if merged.returncode != 0:
        return (merged.stderr or merged.stdout or "git merge --ff-only failed").strip()
    return ""


def advance_stale_chat_checkouts(session: Session, wanted: set[str]) -> int:
    """Bring each checkout in ``wanted`` (worktree row ids) up to its base.

    Re-detects rather than trusting the handed list: the repair writes files, and
    a thread may have started editing in the meantime.
    """
    repaired = 0
    for stale in stale_chat_checkouts(session):
        if stale.row.id not in wanted:
            continue
        refused = advance_chat_checkout(stale)
        if refused:
            logger.warning(
                "Chat worktree %s at %s could not be brought from %s to origin/%s at %s: %s",
                stale.row.id,
                stale.row.worktree_path,
                stale.head[:12],
                stale.base,
                stale.base_tip[:12],
                refused,
            )
            continue
        repaired += 1
    return repaired
