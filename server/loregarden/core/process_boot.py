"""When this server process booted, so a reader can tell its own work from a dead one's.

A builtin orchestration is driven by a thread in the process that claimed it.
After a restart, a run that nothing in this process has renewed since boot has
no driver anywhere: its thread died with the old process. Marked once by the
server's lifespan, before startup recovery; a process that never marks it (the
CLI, a test) reports None, and readers then treat nothing as orphaned.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain.enums import utcnow

_booted_at: datetime | None = None


def mark_booted() -> None:
    global _booted_at  # noqa: PLW0603 - one process-wide fact, written once at boot
    _booted_at = utcnow()


def booted_at() -> datetime | None:
    return _booted_at
