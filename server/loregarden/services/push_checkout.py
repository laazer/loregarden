"""The checkout a control-plane push fires its pre-push hook from.

`git push` runs the repository's pre-push hook in the checkout it was run in,
and lefthook reads that checkout's `lefthook.yml` and scripts. The merge queue
and a tree's publish push commits they cut without a checkout
(`git_merge_noco`), from the workspace's primary checkout, which is whatever the
operator left it: commits behind its remote, or holding uncommitted work.
blobert#117 and lore-eden#78 each failed six staging pushes that way: their
primary checkouts were five commits behind, so the hook ran a `lefthook.yml`
from before their pre-push commands learned to skip a staging push, and the
suites ran on the stale, dirty tree and failed. Nothing in the pushed commit
was wrong.

So the push fires from a checkout this module owns, placed on the pushed
commit: the hook reads the configuration the commit carries, and anything it
does run, runs on the tree being pushed. One per repository, in its git common
directory, reused across pushes so a push pays a checkout of what changed, not
of the whole tree. A lock serializes the pushes that share it.

The hook then runs that commit's suites, so the checkout is prepared as a
ticket tree is (`tree_preparation`) once it is placed. Before that it had
neither `node_modules` nor a `.venv`, because `git clean -x` takes every ignored
directory with it, and loregarden's pre-push refused with `client/node_modules
missing` on commits with nothing wrong with them.

The landing backup (`landing_backup`) pushes from a second one,
`BACKUP_PUSH_CHECKOUT_DIR`: its pushes may run for most of half an hour, and
sharing this one's lock would hold a merge-queue push of the same repository
for that long.
"""

from __future__ import annotations

import fcntl
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.tree_preparation import prepare_tree

#: The checkout's directory, inside the repository's git common directory: out of
#: the work tree, so no `git status` lists it, and shared by every worktree.
PUSH_CHECKOUT_DIR = "loregarden-push-checkout"
#: The landing backup's own push checkout, so it never waits on, or holds, the one above.
BACKUP_PUSH_CHECKOUT_DIR = "loregarden-backup-push-checkout"


class PushCheckoutError(RuntimeError):
    """The checkout could not be placed on the commit; the message is git's."""


def _git(args: list[str], cwd: Path) -> str:
    result = run_git(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"git {args[0]} failed"
        raise PushCheckoutError(f"git {' '.join(args[:2])}: {detail}")
    return result.stdout.strip()


def _registered(repo_root: Path, path: Path) -> bool:
    listed = _git(["worktree", "list", "--porcelain", "-z"], repo_root)
    return any(field == f"worktree {path}" for field in listed.split("\0"))


def _place(repo_root: Path, path: Path, commit: str) -> None:
    if _registered(repo_root, path) and path.is_dir():
        _git(["checkout", "--quiet", "--detach", "--force", commit], path)
        # -ff: also a nested repository a hook left; -x: nothing ignored survives
        # either, so no earlier push's build output reaches this push's hook.
        _git(["clean", "-ffdxq"], path)
        return
    # Missing or never registered: whatever is at the path is ours (it is inside
    # .git, under our name) and a stale registration would refuse the add.
    shutil.rmtree(path, ignore_errors=True)
    _git(["worktree", "prune"], repo_root)
    _git(["worktree", "add", "--quiet", "--detach", "--force", str(path), commit], repo_root)


@contextmanager
def push_checkout(repo_root: Path, commit: str, name: str = PUSH_CHECKOUT_DIR) -> Iterator[Path]:
    """Yield this repository's push checkout ``name``, on ``commit``, prepared, held for the block.

    Prepared without a workspace: a push knows only its repository, so the
    environments the tree's own lockfiles call for are installed, and any setup
    steps a workspace stored are not.

    Raises PushCheckoutError, naming git's refusal, when it cannot be placed.
    """
    common = Path(_git(["rev-parse", "--path-format=absolute", "--git-common-dir"], repo_root))
    path = common / name
    with (common / f"{name}.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            _place(repo_root, path, commit)
            prepare_tree(repo_root, path, None)
            yield path
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
