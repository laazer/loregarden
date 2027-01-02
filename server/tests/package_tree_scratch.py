"""Throwaway modules for the live-tree drift pins.

A pin has to change a file under `server/loregarden` to show that a change is
noticed. It must not be a real one: every other worker, and every Python a test
starts, imports the package from the same checkout. A pin that removed
`websocket_events.py` for a moment failed an unrelated nested run with
`ModuleNotFoundError` (#1708's merge-queue run, 2027-01-01). Nothing imports
these, so changing or removing one breaks nobody.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from tests import source_ast
from tests.package_tree_lock import exclusive as package_tree_exclusive

#: Every throwaway module's name starts with this.
PREFIX = "_package_tree_drift_"
_TEXT = '"""A package-tree drift pin\'s throwaway module; safe to delete."""\n'


@contextmanager
def scratch_modules(*names: str, absent: tuple[str, ...] = ()) -> Iterator[tuple[Path, ...]]:
    """Write ``names`` into the package under the exclusive lock; remove them after.

    ``absent`` are modules the pin itself adds: their paths are yielded after
    ``names``, not written, and removed after with the rest.
    """
    assert all(name.startswith(PREFIX) for name in (*names, *absent)), (names, absent)
    paths = tuple(source_ast.PACKAGE / name for name in (*names, *absent))
    with package_tree_exclusive():
        try:
            for path in paths[: len(names)]:
                path.write_text(_TEXT, encoding="utf-8")
            yield paths
        finally:
            for path in paths:
                path.unlink(missing_ok=True)
