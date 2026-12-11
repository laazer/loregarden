"""Land verification's scratch checkouts, reclaimed with their registration once their maker dies.

Land verification cuts a detached worktree at the candidate merge under
``$TMPDIR/loregarden-land-verify-*/tree`` and removes it in a `finally`. A
killed process runs no `finally`, so a crash anywhere between the `git worktree
add` and the `git worktree remove` left the checkout on disk and registered in
the workspace repository, and nothing ever reclaimed it
(lg-workflow-integrity-3252).

`temp_holders.sweep_orphaned_holders` deletes a holder whose maker is gone, but
only the directory: the repository goes on listing the checkout. And a verifier
waits in the capacity line, sometimes for hours, with its checkout already cut,
so age cannot tell a dead one from a live one. This module finds the
verifier's holders through the registrations themselves and through the temp
directory, and reclaims one only when its maker is known to be gone: by the lock
`temp_holders.held_holder` holds for the holder's life, or, for holders made
before that lock, by the owner claim, a missing directory, or a day of age.

`land_verify_checkout_invariant` runs it on the reconcile pass, at boot and on
the timer.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Workspace
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.process_identity import BootIdentityUnavailable
from loregarden.services.temp_holders import (
    HELD_MARKER,
    OWNER_FILE,
    holder_lock_is_free,
    owner_is_gone,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The prefix every verifier holder gets; the checkout is its `TREE_NAME`.
LAND_VERIFY_HOLDER_PREFIX = "loregarden-land-verify-"
TREE_NAME = "tree"

#: How old a holder that neither a lock nor an owner claim speaks for must be
#: before it is read as abandoned. Only code from before both made such
#: holders, so age is the only evidence left. Measured 2026-12-11: a live
#: verification had waited 39 minutes in the capacity line with its checkout
#: cut. A day is past the suite's own 45-minute limit plus any wait seen in the
#: ledger; a registration whose directory is gone is reclaimed at once.
LEGACY_HOLDER_AGE_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class Abandoned:
    """A verifier holder whose maker is gone, and the repository registering its checkout."""

    holder: Path
    #: Where to run `git worktree remove`; None for a holder no workspace
    #: repository registers (a crash before `git worktree add`).
    repo_root: Path | None
    why: str

    @property
    def tree(self) -> Path:
        return self.holder / TREE_NAME


def _holder_of(registered: str) -> Path | None:
    """The holder a registered worktree path sits in, if it is a verifier's checkout."""
    path = Path(registered)
    if path.name != TREE_NAME or not path.parent.name.startswith(LAND_VERIFY_HOLDER_PREFIX):
        return None
    return path.parent


def _gone_because(holder: Path) -> str:
    """Why ``holder``'s maker is known to be gone; "" when it is not known to be."""
    if not holder.exists():
        return "its directory is gone and only the registration is left"
    if (holder / HELD_MARKER).exists():
        return "the lock its maker held is free" if holder_lock_is_free(holder) else ""
    if (holder / OWNER_FILE).exists():
        # The claim speaks for it, either way: age is evidence only when nothing does.
        try:
            gone = owner_is_gone(holder)
        except BootIdentityUnavailable as exc:
            logger.warning("cannot tell whether the maker of %s is alive: %s", holder, exc)
            return ""
        return "the process its owner file names is gone" if gone else ""
    try:
        age = time.time() - holder.stat().st_mtime
    except FileNotFoundError:
        return "its directory is gone and only the registration is left"
    if age > LEGACY_HOLDER_AGE_SECONDS:
        return f"nothing claims it and it is {int(age // 3600)} hours old"
    return ""


def _workspace_roots(session: Session) -> list[Path]:
    roots: dict[str, Path] = {}
    for workspace in session.exec(select(Workspace)).all():
        root = resolve_workspace_root(workspace)
        if (root / ".git").exists():
            roots.setdefault(str(root.resolve()), root)
    return list(roots.values())


def _registered_holders(repo_root: Path) -> list[Path]:
    """The verifier holders ``repo_root`` registers a worktree in."""
    listed = run_git(
        ["worktree", "list", "--porcelain", "-z"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        # Not an empty answer: a repository that cannot list its worktrees is
        # one whose abandoned checkouts this pass cannot see.
        logger.warning(
            "could not list the worktrees of %s to reclaim land-verify checkouts: %s",
            repo_root,
            (listed.stderr or listed.stdout or "git gave no reason").strip(),
        )
        return []
    holders: list[Path] = []
    for entry in listed.stdout.split("\0"):
        if entry.startswith("worktree "):
            holder = _holder_of(entry.removeprefix("worktree "))
            if holder is not None:
                holders.append(holder)
    return holders


def _unregistered_held_holders(known: set[str]) -> list[Path]:
    """Verifier holders in the temp directory that no workspace registers, made under a lock.

    A crash before `git worktree add` leaves one. Only lock-made holders are
    taken here; an unlocked one is `sweep_orphaned_holders`'s to judge.
    """
    scratch = Path(tempfile.gettempdir())
    try:
        entries = list(os.scandir(scratch))
    except OSError as exc:
        logger.warning("could not list %s to reclaim land-verify holders: %s", scratch, exc)
        return []
    return [
        Path(entry.path)
        for entry in entries
        if entry.name.startswith(LAND_VERIFY_HOLDER_PREFIX)
        and entry.is_dir(follow_symlinks=False)
        and entry.path not in known
        and (Path(entry.path) / HELD_MARKER).exists()
    ]


def abandoned_checkouts(session: Session) -> list[Abandoned]:
    """Every verifier holder whose maker is known to be gone."""
    found: dict[str, Abandoned] = {}
    for repo_root in _workspace_roots(session):
        for holder in _registered_holders(repo_root):
            why = "" if str(holder) in found else _gone_because(holder)
            if why:
                found[str(holder)] = Abandoned(holder, repo_root, why)
    for holder in _unregistered_held_holders(set(found)):
        if holder_lock_is_free(holder):
            found[str(holder)] = Abandoned(holder, None, "the lock its maker held is free")
    return list(found.values())


def reclaim(abandoned: Abandoned) -> bool:
    """Unregister and delete one abandoned checkout; whether both are now gone."""
    if abandoned.repo_root is not None:
        removed = run_git(
            ["worktree", "remove", "--force", str(abandoned.tree)],
            cwd=str(abandoned.repo_root),
            check=False,
            capture_output=True,
            text=True,
        )
        if removed.returncode != 0:
            logger.warning(
                "could not unregister the abandoned land-verify checkout %s from %s: %s",
                abandoned.tree,
                abandoned.repo_root,
                (removed.stderr or removed.stdout or "git gave no reason").strip(),
            )
            return False
    errors: list[str] = []
    shutil.rmtree(
        abandoned.holder,
        onerror=lambda _fn, path, info: errors.append(f"{path}: {info[1]}"),
    )
    if abandoned.holder.exists():
        logger.warning(
            "could not delete the abandoned land-verify holder %s: %s",
            abandoned.holder,
            "; ".join(errors[:3]) or "still there",
        )
        return False
    logger.warning("reclaimed land-verify checkout %s: %s", abandoned.tree, abandoned.why)
    return True
