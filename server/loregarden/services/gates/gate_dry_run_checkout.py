"""A throwaway checkout of a workspace's HEAD, for Gate Studio's "Test checks".

The dry run used to execute draft gate commands in the workspace's shared
checkout. A draft that fixes as it checks (`ruff check --fix`, a formatter) then
rewrote the operator's own working tree, which is the command shape that let
blob-sprite-studio-185 pass its lint gate with the fixes left uncommitted
(lg-milestone-that-2831). Undoing the rewrite afterwards is no answer: the
shared checkout may hold someone's uncommitted edits to the same files.

So the dry run gets a detached worktree at HEAD, with the same linked toolchains
a ticket worktree gets, and it is removed afterwards whatever happened. A
workspace whose root is not a git repository gets no fallback to the shared
checkout: that would bring the hazard back for exactly the workspaces nobody
can roll back.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.toolchain_links import link_ignored_toolchains

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DryRunCheckout:
    """Where the dry run may execute, or why it cannot (`path` is None)."""

    path: Path | None
    #: The commit the checkout holds, for the report.
    head: str = ""
    refusal: str = ""


@contextmanager
def throwaway_checkout(repo_root: Path) -> Iterator[DryRunCheckout]:
    """A detached worktree of `repo_root` at HEAD, removed on exit."""
    if not repo_root.is_dir():
        yield DryRunCheckout(path=None, refusal=f"Workspace repo path does not exist: {repo_root}")
        return
    head = run_git(
        ["rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if head.returncode != 0 or not head.stdout.strip():
        yield DryRunCheckout(
            path=None,
            refusal=(
                f"{repo_root} is not a git repository with a commit, so there is no clean "
                "copy to test the commands on; they are never run in the shared checkout, "
                "where a command that rewrites files would change the operator's tree"
            ),
        )
        return
    sha = head.stdout.strip()
    holder = Path(tempfile.mkdtemp(prefix="loregarden-gate-dry-run-"))
    tree = holder / "tree"
    added = run_git(
        ["worktree", "add", "--detach", str(tree), sha],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if added.returncode != 0:
        shutil.rmtree(holder, ignore_errors=True)
        words = (added.stderr or added.stdout or "git worktree add failed").strip()
        yield DryRunCheckout(path=None, refusal=f"could not make a clean copy to test on: {words}")
        return
    link_ignored_toolchains(repo_root, tree)
    try:
        yield DryRunCheckout(path=tree, head=sha)
    finally:
        removed = run_git(
            ["worktree", "remove", "--force", str(tree)],
            cwd=str(repo_root),
            check=False,
            capture_output=True,
            text=True,
        )
        if removed.returncode != 0:
            logger.warning(
                "gate dry run could not remove its worktree at %s (%s); "
                "`git worktree prune` in %s will clear it",
                tree,
                (removed.stderr or removed.stdout or "git gave no reason").strip(),
                repo_root,
            )
        shutil.rmtree(holder, ignore_errors=True)
