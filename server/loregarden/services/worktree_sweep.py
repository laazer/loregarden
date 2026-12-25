"""Removing idle checkouts nothing tracks, on a timer.

`worktree_lifecycle` retires the checkouts the database records: a ticket's or a
chat thread's. Every other linked worktree of a registered repository is made by
a person or a session (`git worktree add`, Claude Code's `.claude/worktrees`, a
scratch tree under `/private/tmp`) and nothing ever removed one. On 2026-12-19
there were about 110 such trees across five repositories, and once a tree's
`node_modules` became its own directory (`copy_on_write`, #1518) instead of a
link to the parent's, 60 of them held 27.6 GB of the disk's last 12 GB.

The decision is not made here. `disk_usage.safety.assess` already answers "may
this path go?" for Machine -> Disk, and the sweep asks it the same question about
the same path, so the two cannot hold different bars for one directory. That
answer refuses the main checkout, loregarden's own checkout and data, anything
inside `.git` (the publish push checkouts), a tree a process is working in, a
tree an unfinished ticket or a chat thread owns, and a tree whose removal loses
anything: an uncommitted or untracked change, a commit only HEAD reaches, or an
ignored file nothing regenerates (`checkout_guard`).

What the sweep adds is idleness and locks: a tree is only asked about once
nothing has touched its HEAD, index or top level, and its reflog has recorded
nothing, for `worktree_sweep_idle_hours`, and never when someone ran
`git worktree lock` on it.

The removal is `git worktree remove` without `--force`, so git refuses anything
it considers changed, and the branch stays: every commit the tree held is still
reachable after it goes. Unlike Machine -> Disk this deletes rather than moving
to the Trash, because the point is to give the disk back. Each removal is a
`DiskCleanupEvent` (`/disk/cleanup/history`) and a warning in the server log, so
a person whose tree is gone can find out why.

The branches this keeps are `landed_branch_sweep`'s, which runs in the same pass.

A pass is due `worktree_sweep_interval_seconds` after the last one finished, by a
file in the data directory rather than by this process's uptime. The timer used
to sleep the whole interval first, and a server that reloads on every landing
rarely lived that long: 11 of 157 starts between 2026-12-09 and 2026-12-24 did.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.config import settings
from loregarden.core.periodic import run_every
from loregarden.db.session import engine
from loregarden.models.domain import (
    DiskCleanupEvent,
    DiskCleanupMethod,
    DiskCleanupOutcome,
    DiskKind,
    Worktree,
    WorktreeState,
)
from loregarden.services.disk_usage.roots import WorktreeRef, scan_plan
from loregarden.services.disk_usage.safety import assess, build_context
from loregarden.services.disk_usage.store import data_dir
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.reflog_time import last_entry_time
from loregarden.services.landed_branch_sweep import sweep_landed_branches
from loregarden.services.worktree_state import transition
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The files in a worktree's git directory that move when anyone works in it.
#: Its reflog is read by its entries instead: `git gc` rewrites the file.
_ACTIVITY_FILES = ("HEAD", "index")

#: How often the timer asks whether a pass is due.
_DUE_CHECK_SECONDS = 600.0


@dataclass
class SweepReport:
    """What one pass removed, kept and failed to remove."""

    removed: list[str] = field(default_factory=list)
    #: Linked worktrees touched inside the idle window.
    recent: int = 0
    #: The safety check's first reason, and how many trees it kept for it.
    kept: dict[str, int] = field(default_factory=dict)
    #: Trees the check allowed and `git worktree remove` would not remove.
    failed: list[str] = field(default_factory=list)


def _git_dir(tree: Path) -> Path | None:
    """The worktree's own directory under the repository's `.git/worktrees`."""
    try:
        text = (tree / ".git").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    path = Path(text.removeprefix("gitdir:").strip())
    return path if path.is_absolute() else (tree / path).resolve()


def last_activity(tree: Path) -> float | None:
    """When anyone last moved this tree's HEAD, index or top level; None if unreadable.

    The top level is the tree's own directory, whose time moves when an entry is
    added or removed there. A file edited deeper down moves none of these, and
    does not need to: an edit is an uncommitted change, which the safety check
    refuses on its own.
    """
    git_dir = _git_dir(tree)
    if git_dir is None:
        return None
    times: list[float] = []
    for candidate in (tree, *(git_dir / name for name in _ACTIVITY_FILES)):
        try:
            times.append(candidate.stat().st_mtime)
        except FileNotFoundError:  # silent-ok: a tree nothing was staged in has no index
            continue
        except OSError:
            logger.warning("Cannot read %s to judge whether %s is idle", candidate, tree)
            return None
    try:
        moved = last_entry_time(git_dir / "logs" / "HEAD")
    except FileNotFoundError:  # silent-ok: git keeps no reflog here; the files above still answer
        moved = None
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read the reflog of %s to judge whether it is idle: %s", tree, exc)
        return None
    if moved is not None:
        times.append(moved)
    return max(times) if times else None


def _tree_bytes(tree: Path) -> int:
    """Allocated bytes under `tree`, for the cleanup record. A clone counts in full."""
    total = 0
    unreadable = 0
    stack = [tree]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    else:
                        total += entry.stat(follow_symlinks=False).st_blocks * 512
        except OSError:
            unreadable += 1
    if unreadable:
        logger.warning(
            "%d folder(s) under %s could not be read; its recorded size is an undercount",
            unreadable,
            tree,
        )
    return total


def _record(
    session: Session, ref: WorktreeRef, size: int, outcome: DiskCleanupOutcome, detail: str
) -> None:
    session.add(
        DiskCleanupEvent(
            path=str(ref.path),
            size_bytes=size,
            kind=DiskKind.WORKTREE,
            method=DiskCleanupMethod.REMOVE_WORKTREE,
            outcome=outcome,
            detail=detail,
        )
    )


def _retire_rows(session: Session, path: Path) -> None:
    """Settle every row still naming the removed checkout. `git worktree remove` unregistered it."""
    for row in session.exec(select(Worktree).where(Worktree.state != WorktreeState.CLEANUP)).all():
        if row.worktree_path and Path(row.worktree_path).resolve() == path:
            transition(row, WorktreeState.CLEANUP, caller="worktree_sweep._retire_rows")
            session.add(row)


def _remove(session: Session, ref: WorktreeRef, idle_hours: float, report: SweepReport) -> None:
    size = _tree_bytes(ref.path)
    removed = run_git(
        ["worktree", "remove", str(ref.path)],
        cwd=str(ref.repo_root),
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    branch = ref.branch or "no branch (detached HEAD, reachable from another ref)"
    if removed.returncode != 0:
        why = (removed.stderr or removed.stdout or "").strip()[:400]
        logger.warning("Could not remove idle worktree %s: %s", ref.path, why)
        _record(session, ref, size, DiskCleanupOutcome.FAILED, f"git worktree remove: {why}")
        report.failed.append(str(ref.path))
        return
    _retire_rows(session, ref.path)
    detail = f"Idle {idle_hours:.0f}h; branch {branch} keeps every commit."
    logger.warning("Removed idle worktree %s (%s)", ref.path, detail)
    _record(session, ref, size, DiskCleanupOutcome.DELETED, detail)
    report.removed.append(str(ref.path))


def sweep_idle_worktrees(
    session: Session, *, now: float | None = None, idle_hours: float | None = None
) -> SweepReport:
    """Remove every linked worktree idle past the window that the safety check allows."""
    now = time.time() if now is None else now
    idle_hours = settings.worktree_sweep_idle_hours if idle_hours is None else idle_hours
    plan = scan_plan(session)
    for slug in plan.unreadable_workspaces:
        logger.warning("Idle worktree sweep could not list the worktrees of %s", slug)
    context = build_context(session, plan)
    report = SweepReport()
    for ref in plan.worktrees.values():
        if ref.is_main:
            continue
        git_dir = _git_dir(ref.path)
        if git_dir is not None and (git_dir / "locked").exists():
            report.kept["it is locked"] = report.kept.get("it is locked", 0) + 1
            continue
        touched = last_activity(ref.path)
        if touched is None:
            report.kept["its activity cannot be read"] = (
                report.kept.get("its activity cannot be read", 0) + 1
            )
            continue
        idle = (now - touched) / 3600
        if idle < idle_hours:
            report.recent += 1
            continue
        verdict = assess(context, str(ref.path))
        if not verdict.allowed or verdict.method is not DiskCleanupMethod.TRASH_WORKTREE:
            reason = verdict.reasons[0] if verdict.reasons else "not judged a worktree"
            report.kept[reason] = report.kept.get(reason, 0) + 1
            continue
        _remove(session, ref, idle, report)
    session.commit()
    return report


def _last_pass_file() -> Path:
    return data_dir() / "worktree-sweep.last"


def pass_is_due(interval_seconds: float, *, now: float | None = None) -> bool:
    """Whether the last finished pass, in this process or an earlier one, is that long ago."""
    now = time.time() if now is None else now
    try:
        finished = _last_pass_file().stat().st_mtime
    except FileNotFoundError:
        return True
    return now - finished >= interval_seconds


def _tick(interval_seconds: float) -> None:
    if not pass_is_due(interval_seconds):
        return
    with Session(engine) as session:
        report = sweep_idle_worktrees(session)
        # After the trees: a branch whose checkout just went can now be judged.
        branches = sweep_landed_branches(session)
    # Only a pass that finished counts, so one that raised is tried again.
    _last_pass_file().touch()
    logger.info(
        "Idle worktree sweep: removed %d, failed %d, kept %d, recent %d",
        len(report.removed),
        len(report.failed),
        sum(report.kept.values()),
        report.recent,
    )
    logger.info(
        "Landed branch sweep: deleted %d, failed %d, unreadable workspaces %d",
        len(branches.deleted),
        len(branches.failed),
        len(branches.unreadable),
    )


def start_worktree_sweep_loop(interval_seconds: float | None = None) -> asyncio.Task | None:
    """Start the sweep's own timer, or return None when the interval disables it.

    Its own timer rather than a reconcile step: a pass asks git and `lsof` about
    every worktree of every repository, which is seconds of work the 30-second
    reconcile pass should not wait behind, and nothing about it is urgent.
    """
    if interval_seconds is None:
        interval_seconds = settings.worktree_sweep_interval_seconds
    if interval_seconds <= 0:
        logger.info("Idle worktree sweep disabled (interval=%s)", interval_seconds)
        return None
    return asyncio.create_task(
        run_every(
            min(interval_seconds, _DUE_CHECK_SECONDS),
            lambda: _tick(interval_seconds),
            logger=logger,
            what="Idle worktree sweep",
        )
    )
