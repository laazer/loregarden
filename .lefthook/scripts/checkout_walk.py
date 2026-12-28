"""Walk one checkout's files without entering another checkout nested inside it.

Claude Code keeps worktrees at `.claude/worktrees/<name>`, inside the primary
checkout. A gate that walks the disk there reads whole copies of the repository:
a staged function is then a duplicate of itself, and a copy's `package.json`
answers for this one. Being gitignored does not hide them from a disk walk.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path


def _is_checkout(path: Path) -> bool:
    """A `.git` file marks a worktree or submodule, a `.git` directory a clone."""
    return os.path.exists(path / ".git")


def walk_checkout(root: Path, *, pruned: frozenset[str]) -> Iterator[Path]:
    """Every file under ``root`` that belongs to ``root``'s own checkout.

    Directories named in ``pruned`` are not entered. ``root`` itself is always
    walked: a gate usually runs in a worktree, whose root has a `.git` of its own.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        # In place, so os.walk does not descend into what is dropped.
        dirnames[:] = [d for d in dirnames if d not in pruned and not _is_checkout(here / d)]
        for filename in filenames:
            yield here / filename
