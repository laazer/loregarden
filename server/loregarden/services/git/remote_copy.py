"""Whether a branch's remote tip is only a rewritten copy of the local branch's work.

A publish pushes a thread's branch with a plain `git push`, and git refuses it as
non-fast-forward whenever the remote moved off the local history, even when the
remote holds nothing the local branch lacks. On 2026-12-15 and 2026-12-16 one
Drive thread's publishes were refused that way four times, with no live merge
queue entry to explain it:

- the merge queue had pushed its staged cut (the branch squashed onto the base's
  tip) to the PR branch, and the entry then failed, leaving the cut there;
- the agent rebased its branch while its own background push of the commit from
  before the rebase was still running, and that push landed after the rebase.

In both the remote's extra commits are copies of local work, so replacing them
loses nothing. Anything else is someone's work, and the refusal stands.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RemoteCopy:
    """The remote tip that may be replaced, and why it is only a copy."""

    sha: str
    why: str


def _git(repo_root: Path, args: list[str], what: str) -> str | None:
    """Git's stdout, or None when it failed (logged at warning: the caller then
    keeps the push's own refusal, which is what the operator sees)."""
    read = run_git(args, cwd=repo_root, check=False, capture_output=True, text=True)
    if read.returncode != 0:
        logger.warning("Could not %s in %s: %s", what, repo_root, (read.stderr or "").strip())
        return None
    return read.stdout.strip()


def _merged_tree(repo_root: Path, tip: str, other: str) -> str | None:
    """The tree of ``other`` merged into ``tip``, or None on a conflict or a git failure.

    A conflict exits 1 and is an answer, not an error: the two disagree, so
    ``other`` is not a copy.
    """
    merged = run_git(
        ["merge-tree", "--write-tree", "--no-messages", tip, other],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if merged.returncode == 1:
        return None
    if merged.returncode != 0:
        logger.warning(
            "Could not merge %s into %s in %s: %s",
            other,
            tip[:12],
            repo_root,
            (merged.stderr or "").strip(),
        )
        return None
    return merged.stdout.strip().splitlines()[0]


def remote_copy_of(repo_root: Path, branch: str, tip: str, base: str) -> RemoteCopy | None:
    """The remote tip of ``branch`` when it holds nothing beyond ``base`` and ``tip``.

    Judged by content, because every way the remote gets rewritten changes the
    commits: a rebase rewrites them, the queue squashes them onto the base, and
    either may be older than ``tip``. The remote is a copy when merging it into
    ``tip`` gives exactly the tree that merging ``base`` into ``tip`` gives.

    None when the remote holds anything else, when it is already an ancestor of
    ``tip`` (that refusal was not a fast-forward problem, so leasing over it
    fixes nothing), and when git could not say.
    """
    remote_ref, base_ref = f"refs/remotes/origin/{branch}", f"refs/remotes/origin/{base}"
    fetched = _git(
        repo_root,
        [
            "fetch",
            "--no-tags",
            "-q",
            "origin",
            f"+refs/heads/{branch}:{remote_ref}",
            f"+refs/heads/{base}:{base_ref}",
        ],
        f"fetch {branch} and {base}",
    )
    held = _git(repo_root, ["rev-parse", remote_ref], f"read {remote_ref}")
    if fetched is None or not held or held == tip:
        return None
    ancestor = run_git(
        ["merge-base", "--is-ancestor", held, tip], cwd=repo_root, check=False, capture_output=True
    )
    if ancestor.returncode == 0:
        return None
    with_remote = _merged_tree(repo_root, tip, held)
    if with_remote is None or with_remote != _merged_tree(repo_root, tip, base_ref):
        return None
    return RemoteCopy(held, f"it holds nothing that {base} and this branch do not")
