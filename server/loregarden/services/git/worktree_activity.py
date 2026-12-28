"""When anyone last worked in a linked worktree, read from what git keeps about it."""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.services.git.reflog_time import last_entry_time

logger = logging.getLogger(__name__)

#: The files in a worktree's git directory that move when anyone works in it.
#: Its reflog is read by its entries instead: `git gc` rewrites the file.
_ACTIVITY_FILES = ("HEAD", "index")


def git_dir_of(tree: Path) -> Path | None:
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
    git_dir = git_dir_of(tree)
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
