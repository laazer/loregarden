"""The gitignored paths in a tree: what a build leaves that no commit carries."""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath

from loregarden.services.git.git_subprocess import git_in, git_words

logger = logging.getLogger(__name__)

#: Written by running tests or linters at all; never what a check was missing.
_TOOL_CACHES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})


def ignored_paths(tree: Path) -> frozenset[str]:
    """Each gitignored file in ``tree``, a wholly ignored directory as one path."""
    listed = git_in(
        tree, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"
    )
    if listed.returncode != 0:
        logger.warning(
            "Cannot list ignored files in %s: %s", tree, git_words(listed, "git ls-files")
        )
        return frozenset()
    return frozenset(
        path
        for path in listed.stdout.split("\0")
        if path and not _TOOL_CACHES.intersection(PurePosixPath(path).parts)
    )
