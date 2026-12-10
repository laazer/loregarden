"""Has a file changed, and stopped changing? Asked by a wrapper that restarts its command.

`loregarden instance run --restart-on node_modules/.package-lock.json` is the
reason: npm rewrites that file at the end of every install, and a running Vite
never notices one. It compares the lockfile hash only when its dependency
optimizer starts, while `npm ci` has already deleted the pre-bundled
`node_modules/.vite` it serves from, so the next page load asks for files that
no longer exist.

An install takes a while and the file can be missing in the middle of one, so a
change counts only once the file exists again and has held the same stamp for
`settle_seconds`: a restart into a half-installed `node_modules` would fail.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

#: How long a new stamp has to hold before it counts as a change.
SETTLE_SECONDS = 3.0


class SettledFileChange:
    """`changed()` is true once per change to ``path`` that has settled."""

    def __init__(
        self,
        path: Path,
        *,
        settle_seconds: float = SETTLE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._path = path
        self._settle_seconds = settle_seconds
        self._clock = clock
        self._seen = self._stamp()
        self._pending: int | None = None
        self._pending_since = 0.0

    def _stamp(self) -> int | None:
        try:
            return self._path.stat().st_mtime_ns
        except (
            FileNotFoundError
        ):  # silent-ok: a missing file is a stamp of its own; an install is under way
            return None

    def changed(self) -> bool:
        stamp = self._stamp()
        if stamp is None or stamp == self._seen:
            self._pending = None
            return False
        if stamp != self._pending:
            self._pending, self._pending_since = stamp, self._clock()
            return False
        if self._clock() - self._pending_since < self._settle_seconds:
            return False
        self._seen, self._pending = stamp, None
        return True
