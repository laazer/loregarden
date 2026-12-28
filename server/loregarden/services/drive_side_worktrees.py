"""Commits a Drive thread made in a checkout of its own, on a branch it carries, never pushed.

`chat_publish.unpushed_thread_work` reads the worktree loregarden made for the
thread's latest run. A thread fixing a tree's PR often works elsewhere: it adds
a worktree on the PR's head (`git worktree add /tmp/lg817-pub
origin/publish/integration/lg-carry-product-817`), commits there and pushes from
there. On PR #1393 (2026-12-15) it committed three fixes in such a checkout,
reported them, and never pushed them; nothing looked until its next turn found
them by hand.

Which checkout is the thread's is not recorded anywhere, so this reads it from
the commits: a worktree of the workspace's repository whose HEAD has commits no
remote has and the base lacks, built on the remote tip of a branch this
initiative carries. Another session's checkout on the same branch would match
too; it holds the same initiative's unpushed work, which is worth a wake either way.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.chat_publish import unpublished_commits
from loregarden.services.git.git_subprocess import run_git

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SideWork:
    #: The checkout holding the commits.
    path: str
    #: Its HEAD, so a wake names one state of it.
    head: str
    #: The remote branch the commits sit on top of ("origin/publish/integration/x").
    onto: str
    commits: int


def _remote_tips(repo_root: Path, branches: Iterable[str]) -> list[tuple[str, str]] | None:
    """(sha, remote ref) for every remote copy of ``branches``; None when git failed."""
    patterns = [f"refs/remotes/*/{branch}" for branch in sorted(set(branches)) if branch]
    if not patterns:
        return []
    listed = run_git(
        ["for-each-ref", "--format=%(objectname) %(refname:short)", *patterns],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        logger.warning(
            "Could not read remote tips in %s: %s", repo_root, (listed.stderr or "").strip()
        )
        return None
    tips = []
    for line in listed.stdout.splitlines():
        sha, _, ref = line.partition(" ")
        if sha and ref:
            tips.append((sha, ref))
    return tips


def _worktrees(repo_root: Path) -> list[tuple[Path, str]] | None:
    """(path, HEAD) for every worktree of the repository but ``repo_root``; None when git failed."""
    listed = run_git(
        ["worktree", "list", "--porcelain", "-z"],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        logger.warning(
            "Could not list worktrees of %s: %s", repo_root, (listed.stderr or "").strip()
        )
        return None
    found: list[tuple[Path, str]] = []
    path: Path | None = None
    for field in listed.stdout.split("\0"):
        if field.startswith("worktree "):
            path = Path(field.removeprefix("worktree "))
        elif field.startswith("HEAD ") and path is not None:
            if path.resolve() != repo_root.resolve() and path.is_dir():
                found.append((path, field.removeprefix("HEAD ")))
            path = None
    return found


def _is_ancestor(repo_root: Path, ancestor: str, head: str) -> bool:
    proc = run_git(
        ["merge-base", "--is-ancestor", ancestor, head],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode not in (0, 1):
        logger.warning(
            "Could not compare %s with %s in %s: %s",
            ancestor,
            head,
            repo_root,
            (proc.stderr or "").strip(),
        )
    return proc.returncode == 0


def unpushed_side_work(repo_root: Path, base: str, branches: Iterable[str]) -> SideWork | None:
    """The first worktree holding unpushed commits on top of a remote copy of ``branches``.

    None when there is none, and when git could not answer (logged): Drive asks
    again on its next tick, and an unanswered read must not wake the thread.
    """
    tips = _remote_tips(repo_root, branches)
    if not tips:
        return None
    worktrees = _worktrees(repo_root)
    for path, head in worktrees or []:
        if any(head == sha for sha, _ in tips):
            continue
        commits = unpublished_commits(path, base)
        if not commits:
            continue
        for sha, ref in tips:
            if _is_ancestor(repo_root, sha, head):
                return SideWork(path=str(path), head=head, onto=ref, commits=commits)
    return None
