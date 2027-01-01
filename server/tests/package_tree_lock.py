"""Cross-process lock so a live-tree pin is not read as concurrent drift.

pytest-xdist workers share the checkout. A pin that rewrites, adds, or removes
`server/loregarden/**/*.py` holds this exclusive; `package_trees` parse, the
census comparator, and the session check take it shared, so they wait until the
pin restores. A nested pytest the pin launched skips the lock: the parent
already holds exclusive, and taking shared in the child would deadlock.

A real mid-run edit does not take this lock, so the session check still fails.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import loregarden

SKIP_ENV = "LOREGARDEN_PACKAGE_TREE_LOCK_SKIP"

_PACKAGE = Path(loregarden.__file__).resolve().parent
_held_exclusive = 0


def _lock_path() -> Path:
    digest = hashlib.sha256(str(_PACKAGE).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"loregarden-package-tree-{digest}.lock"


def _skipping() -> bool:
    return os.environ.get(SKIP_ENV) == "1"


def _open_lock() -> int:
    return os.open(_lock_path(), os.O_CREAT | os.O_RDWR, 0o644)


@contextmanager
def shared() -> Iterator[None]:
    """Wait until no pin holds the live tree, then read or snapshot it."""
    if _skipping() or _held_exclusive:
        yield
        return
    fd = _open_lock()
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextmanager
def exclusive() -> Iterator[None]:
    """Hold the live tree for a pin's rewrite, add, or remove, including restore."""
    global _held_exclusive
    if _skipping():
        yield
        return
    if _held_exclusive:
        _held_exclusive += 1
        try:
            yield
        finally:
            _held_exclusive -= 1
        return
    fd = _open_lock()
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _held_exclusive = 1
        try:
            yield
        finally:
            _held_exclusive = 0
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
