"""The one way loregarden makes a tree it runs code in ready to run that code.

A worktree holds what git tracks and nothing it ignores: no `node_modules`, no
`.venv`, no `.env`. Each kind of missing thing was found the hard way, and each
fix went into the one place that met it. `toolchain_links` came after every
loregarden landing was refused for want of `client/node_modules` (84 of 84 from
2026-11-02); `worktree_environment` after 88 ticket runs across three
workspaces met `No module named …` in the 30 days to 2026-12-10. But the
callers were left to know both: ticket trees and land verification called the
two in turn, the gate dry run called one, and the push checkout, the review
checkout and the integration-merge checkout called neither. A pre-push hook fired
from a push checkout reported `client/node_modules missing` for a commit with
nothing wrong with it.

So every tree loregarden cuts and then runs code in goes through here:

- `prepare_tree` gives a tree its dependencies and environments, in order. A
  tree that already has them costs a hash (`worktree_environment`'s record).
- `throwaway_tree` cuts a detached tree at a commit in a holder the sweep can
  reclaim, prepares it, and removes both when the block ends, logging a removal
  that fails rather than leaking a registration nothing prunes.

`tests/test_tree_preparation_conformance.py` lists every `git worktree add` in
the package and fails on one whose module neither calls these nor states why it
needs nothing, so the next tree cut cannot quietly skip them.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Workspace
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.temp_holders import held_holder
from loregarden.services.toolchain_links import link_ignored_toolchains
from loregarden.services.worktree_environment import EnvironmentReport, provision_worktree

logger = logging.getLogger(__name__)

#: The tree's directory inside its holder.
TREE_NAME = "tree"


def prepare_tree(repo_root: Path, tree: Path, workspace: Workspace | None) -> EnvironmentReport:
    """Give ``tree`` what git never puts in one: dependencies, then its environments.

    ``workspace`` carries the steps an operator stored for it; without one (a
    push knows only its repository) the steps detected from the tree's own
    lockfiles still run. A failed install is in the report, and logged by
    `provision_worktree`; whether to refuse on it is the caller's decision,
    because a tree that installs badly can still run commands that report for
    themselves.
    """
    link_ignored_toolchains(repo_root, tree)
    return provision_worktree(workspace, repo_root, tree)


@dataclass(frozen=True)
class ThrowawayTree:
    """A tree `throwaway_tree` cut, or why it could not (``path`` is None)."""

    path: Path | None
    #: The directory holding the tree, for files that belong beside it.
    holder: Path | None
    #: What preparing it did; None when it was not prepared.
    environment: EnvironmentReport | None = None
    refusal: str = ""


@contextmanager
def throwaway_tree(
    repo_root: Path,
    commit: str,
    *,
    prefix: str,
    workspace: Workspace | None,
    prepare: bool = True,
) -> Iterator[ThrowawayTree]:
    """A detached worktree of ``repo_root`` at ``commit``, removed with its holder on exit.

    ``prepare=False`` leaves the preparation to the caller, for one that must
    install under a lease it takes after the tree exists; it calls `prepare_tree`
    itself. A tree that could not be cut is yielded with ``path`` None and git's
    words in ``refusal``.
    """
    with held_holder(prefix) as holder:
        tree = holder / TREE_NAME
        added = run_git(
            ["worktree", "add", "--detach", str(tree), commit],
            cwd=str(repo_root),
            check=False,
            capture_output=True,
            text=True,
        )
        if added.returncode != 0:
            shutil.rmtree(holder, ignore_errors=True)
            words = (added.stderr or added.stdout or "git worktree add failed").strip()
            yield ThrowawayTree(path=None, holder=None, refusal=words)
            return
        try:
            environment = prepare_tree(repo_root, tree, workspace) if prepare else None
            yield ThrowawayTree(path=tree, holder=holder, environment=environment)
        finally:
            _remove(repo_root, tree)
            shutil.rmtree(holder, ignore_errors=True)


def _remove(repo_root: Path, tree: Path) -> None:
    # It must not raise over whatever the block returned, so a failure is logged
    # rather than raised; but it IS logged, because a `worktree remove` that
    # quietly does nothing leaks one registration per use.
    removed = run_git(
        ["worktree", "remove", "--force", str(tree)],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if removed.returncode != 0:
        logger.warning(
            "Could not remove the throwaway worktree at %s (%s); `git worktree prune` in %s "
            "clears it once the directory is gone",
            tree,
            (removed.stderr or removed.stdout or "git gave no reason").strip(),
            repo_root,
        )
