"""The base a tree's integration branch is cut from and refreshed with: what has landed.

`base_branch` names a local branch. In loregarden's own checkout `follow_main`
keeps it at origin; in every other workspace nothing does. The merge queue
lands on origin, and the local branch moves only when someone pulls. On
2026-12-18 blobert's local `main` was ten commits behind origin and lore-eden's
six, so every tree in them was cut from that old code:

- the nightly canary ran blobert's handoff gate from before blobert#119, whose
  pair table did not know the workflow's own `ac_gatekeeper → learning`;
- five blobert integration branches lacked blobert#118 and failed its pre-push.

So the base tip read for creating and refreshing an integration branch is
origin's whenever origin's holds the local tip, which is when the local branch
is merely behind. The local tip is kept when it has commits origin lacks (a
person's unpushed work decides), and when the repository has no origin or
fetching fails (that is logged). The local branch itself is never moved: it may
be checked out, with a person's uncommitted changes in it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.services.git.git_merge_noco import BranchTips, is_ancestor, read_branch_tips
from loregarden.services.git.remote_base import REMOTE, fetch_base

logger = logging.getLogger(__name__)


def landed_base_tips(repo_root: Path, branch: str, base: str) -> BranchTips:
    """``branch``'s and ``base``'s tips, with ``base`` read as origin's when that is ahead.

    Whether there is an origin is read from its tracking ref, in the same
    `for-each-ref` as the two tips: a stage start is held to a git-process
    ceiling (`test_stage_git_snapshot`), and a repository with no origin, which
    has nothing to fetch, must not pay a process to find that out.
    """
    tracking = f"refs/remotes/{REMOTE}/{base}"
    read = read_branch_tips(repo_root, branch, base, also=(tracking,))
    tips = BranchTips(shas={k: v for k, v in read.shas.items() if k != tracking}, error=read.error)
    local = tips.of(base)
    if not local or not read.of(tracking):
        return tips
    remote, failure = fetch_base(repo_root, base)
    if failure:
        logger.warning("Integration branch %s takes local %s: %s", branch, base, failure)
        return tips
    if remote == local or not is_ancestor(repo_root, local, remote):
        return tips
    logger.info(
        "Integration branch %s takes origin's %s (%s): local %s (%s) is behind it",
        branch,
        base,
        remote[:12],
        base,
        local[:12],
    )
    return BranchTips(shas={**tips.shas, base: remote}, error=tips.error)
