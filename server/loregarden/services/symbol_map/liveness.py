"""Whether the writer that stamped a partition is still there.

A leaf: it imports one model and nothing else from this package, so the three
modules that need the answer — the writer that sets the stamp (`refresh`), the
reader that interprets it (`freshness`) and the invariant that repairs it
(`partitions`) — all import it at module scope. It lived in `refresh` first,
which forced each of the other two into a function-local import to dodge the
`refresh -> freshness` cycle; a lazy import is how a cycle hides rather than
how it is resolved.

**The state this exists for.** `refresh._stamp_building` sets
`refresh_started_at` before the analysis pass, and it is cleared by the
transaction that publishes the rows or by `refresh_symbol_map`'s
`except BaseException` — which a SIGKILL skips. Nothing else clears it. So the
stamp outlives its writer, and the only thing that tells a live peer from a
dead one is how long the stamp has stood.
"""

from __future__ import annotations

from datetime import timedelta, timezone

from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_tables import SymbolMapPartition

#: How long a `refresh_started_at` stamp may stand before its writer is taken
#: to be gone. A MEASURED run, 2026-12-29, this checkout, scratch SQLite under
#: a 1-cpu lease — not production telemetry: `RefreshReport.elapsed_ms` is
#: persisted nowhere, so the live database holds no observed durations, and a
#: later reader deciding whether to move this number needs that distinction.
#: Cold full build 12,679 ms over 5,513 files; warm no-change 82-87 ms;
#: 1,520 paths behind 3,467 ms. Ten minutes is 47x the cold build, which
#: covers the contention this machine has (~90 live worktrees, parallel stage
#: dispatch, SQLite serialising writers so the write window waits behind
#: unrelated work). Being wrong is cheap in BOTH directions, which is what
#: makes the number affordable: too long and a dead stamp reads `building` for
#: ten minutes longer than it must, against forever today; too short and a
#: live peer is called interrupted, which starts no refresh, deletes no row
#: and drops no content — the classification authorises nothing.
INTERRUPTED_REFRESH_AFTER = timedelta(minutes=10)


def stamp_age(partition: SymbolMapPartition) -> timedelta | None:
    """How long this partition's BUILDING stamp has stood, or None if unstamped.

    The stored value reads back naive because SQLAlchemy's SQLite `DateTime`
    drops the tzinfo on write; it is UTC either way.
    """
    stamped_at = partition.refresh_started_at
    if stamped_at is None:
        return None
    if stamped_at.tzinfo is None:
        stamped_at = stamped_at.replace(tzinfo=timezone.utc)
    return utcnow() - stamped_at


__all__ = ["INTERRUPTED_REFRESH_AFTER", "stamp_age"]
