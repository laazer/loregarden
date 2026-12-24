"""A throwaway checkout of a workspace's HEAD, for Gate Studio's "Test checks".

The dry run used to execute draft gate commands in the workspace's shared
checkout. A draft that fixes as it checks (`ruff check --fix`, a formatter) then
rewrote the operator's own working tree, which is the command shape that let
blob-sprite-studio-185 pass its lint gate with the fixes left uncommitted
(lg-milestone-that-2831). Undoing the rewrite afterwards is no answer: the
shared checkout may hold someone's uncommitted edits to the same files.

So the dry run gets a detached worktree at HEAD, prepared as a ticket worktree
is (`tree_preparation`: dependencies and environments, not only the linked
toolchains it once had, so a draft `pytest` gate is not judged on a tree with no
`.venv`), and it is removed afterwards whatever happened. A
workspace whose root is not a git repository gets no fallback to the shared
checkout: that would bring the hazard back for exactly the workspaces nobody
can roll back.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Workspace
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.tree_preparation import throwaway_tree


@dataclass(frozen=True)
class DryRunCheckout:
    """Where the dry run may execute, or why it cannot (`path` is None)."""

    path: Path | None
    #: The commit the checkout holds, for the report.
    head: str = ""
    refusal: str = ""


@contextmanager
def throwaway_checkout(repo_root: Path, workspace: Workspace | None) -> Iterator[DryRunCheckout]:
    """A prepared, detached worktree of `repo_root` at HEAD, removed on exit."""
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
    with throwaway_tree(
        repo_root, sha, prefix="loregarden-gate-dry-run-", workspace=workspace
    ) as cut:
        if cut.path is None:
            yield DryRunCheckout(
                path=None, refusal=f"could not make a clean copy to test on: {cut.refusal}"
            )
            return
        yield DryRunCheckout(path=cut.path, head=sha)
