"""Freeing an integration branch that an abandoned worktree still has checked out.

A branch cannot move under a checkout holding edits of its own
(`git_checkouts.refuse_before_moving`), and nothing ever cleared that refusal.
On 2026-12-28 a merge left half finished on 2026-10-13 in `blobert-merge-sdf14`
still held `integration/blob-procedural-sdf-14`: four merge turns in a row
resolved the same conflict and were thrown away at the move, and no ticket in
the tree could start.

The checkout is parked, not cleaned. A new `parked/...` branch is made at the
commit it stands on and its HEAD is pointed there, which touches neither its
index, its files nor a merge in progress. Whoever comes back finds everything as
they left it, and a commit made there lands on a branch with a name.

Only a linked worktree holding an `integration/` branch is parked, and only once
nobody is working in it. A ticket's own worktree belongs on its ticket's branch,
and a repository's main checkout is a person's.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from loregarden.services.disk_usage.process_cwds import list_process_cwds
from loregarden.services.git import git_checkouts
from loregarden.services.git.git_checkouts import CheckoutLookupError
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.git.git_subprocess import git_in, git_words
from loregarden.services.git.worktree_activity import last_activity

logger = logging.getLogger(__name__)

PARKED_PREFIX = "parked/"
_INTEGRATION_PREFIX = "integration/"

#: How long a checkout holding an integration branch must be untouched to be parked.
CHECKOUT_PARK_IDLE_HOURS = 1


def free_branch(repo_root: Path, branch: str) -> str:
    """Park the abandoned checkouts keeping ``branch`` from moving; "" when it can move.

    Otherwise the refusal a move would get now, and why its checkout was not
    parked. Asked before a merge turn is paid for as well as at the move itself.
    """
    try:
        for checkout in git_checkouts.checkouts_holding(repo_root, branch):
            tip = rev(checkout, "HEAD")
            in_the_way = git_checkouts.refuse_before_moving([checkout], before=tip, after=tip)
            if not in_the_way:
                continue
            kept = _why_not_parked(checkout, branch) or _park(checkout, branch, tip)
            if kept:
                return f"{in_the_way}. It was not parked: {kept}"
    except CheckoutLookupError as exc:
        return f"whether a worktree has {branch} checked out could not be read: {exc}"
    return ""


def _why_not_parked(checkout: Path, branch: str) -> str:
    """Why ``checkout`` must be left on ``branch``; "" when nobody is working in it."""
    if not branch.startswith(_INTEGRATION_PREFIX):
        return "only a checkout of an integration branch is"
    touched = _last_touched(checkout)
    if touched is None:
        return "it is the main checkout, or when it was last used could not be read"
    idle_hours = (time.time() - touched) / 3600
    if idle_hours < CHECKOUT_PARK_IDLE_HOURS:
        return f"it was used in the last {CHECKOUT_PARK_IDLE_HOURS}h"
    processes = list_process_cwds()
    if processes is None:
        return "running processes could not be listed, so one may be using it"
    here = checkout.resolve()
    users = [f"{name} (pid {pid})" for pid, name, cwd in processes if cwd.is_relative_to(here)]
    return f"in use by {', '.join(users[:3])}" if users else ""


def _last_touched(checkout: Path) -> float | None:
    """`last_activity`, and the edited files' own times, which it does not read."""
    touched = last_activity(checkout)
    if touched is None:
        return None
    for record in git_checkouts.dirt_in(checkout):
        try:
            touched = max(touched, (checkout / record[3:]).lstat().st_mtime)
        except FileNotFoundError:  # silent-ok: a deleted file has no time; the others answer
            continue
        except OSError as exc:
            logger.warning("Cannot read %s to judge whether it is idle: %s", checkout, exc)
            return None
    return touched


def _park(checkout: Path, branch: str, tip: str) -> str:
    """Put ``checkout`` on a new branch at ``tip``, touching nothing else; "" or git's words."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", checkout.name)
    parked = f"{PARKED_PREFIX}{name}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"
    made = git_in(checkout, "branch", "--no-track", parked, tip)
    if made.returncode != 0:
        return git_words(made, "git branch failed")
    why = f"abandoned_checkouts: free {branch}"
    # `checkout` and `switch` both refuse or rewrite a merge in progress; this only names HEAD.
    moved = git_in(checkout, "symbolic-ref", "-m", why, "HEAD", f"refs/heads/{parked}")
    if moved.returncode != 0:
        return git_words(moved, "git symbolic-ref failed")
    logger.warning(
        "Parked the abandoned checkout %s on %s so %s can move; its edits are untouched",
        checkout,
        parked,
        branch,
    )
    return ""
