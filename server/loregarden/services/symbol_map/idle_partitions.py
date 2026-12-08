"""Retiring a partition whose checkout has gone idle (lg-workflow-integrity-3070).

`partitions.py` retires a partition when its checkout leaves the disk. Ticket
worktrees on this machine mostly do not leave: on 2026-12-07 all 90 registered
checkouts were still on disk, and the map held 387,944 file rows (~2.1 GB with
symbols and indexes) of which 109,867 were distinct, because every new
worktree is seeded with a full copy of its ancestor's map
(`refresh.seed_from_ancestor`). So the map grew with the worktrees nobody
removed, not with the code.

A partition nobody has refreshed within `RETENTION` is retired. Nothing is lost
that a run needs: the next run in that checkout re-seeds it from an ancestor and
refreshes it at entry (`refresh_at_run_entry`), and until then its consumers fall
back to live grep, which is the designed degradation. Each workspace's most
recently built partition is kept whatever its age, because it is the seed the
next worktree is cut from; retiring it would turn that run's seed into a cold
build.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from loregarden.models.domain import InvariantReentry
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_tables import SymbolMapPartition
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.symbol_map.partitions import delete_partition
from sqlmodel import Session, col, select

#: How long a checkout's map outlives its last refresh. Measured 2026-12-07:
#: 51 of 90 partitions were refreshed within a day, 28 not for 3 days or more.
RETENTION = timedelta(days=3)


def _built(row: SymbolMapPartition) -> datetime:
    """`built_at` as aware UTC: stamped aware, it reads back naive from SQLite."""
    stamp = row.built_at
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def _newest_per_workspace(rows: Sequence[SymbolMapPartition]) -> set[str]:
    newest: dict[str, SymbolMapPartition] = {}
    for row in rows:
        kept = newest.get(row.workspace_id)
        if kept is None or _built(row) > _built(kept):
            newest[row.workspace_id] = row
    return {row.id for row in newest.values()}


def _is_idle(row: SymbolMapPartition, cutoff: datetime) -> bool:
    return row.refresh_started_at is None and _built(row) < cutoff


def idle_partitions(session: Session) -> list[Violation]:
    """Partitions not refreshed within `RETENTION`, less each workspace's newest."""
    rows = session.exec(select(SymbolMapPartition).order_by(col(SymbolMapPartition.built_at))).all()
    keep = _newest_per_workspace(rows)
    cutoff = utcnow() - RETENTION
    return [
        Violation(
            subject_id=row.id,
            ticket_id=None,
            entered_at=_built(row) + RETENTION,
            detail=(
                f"symbol map partition for {row.checkout_root} was last refreshed "
                f"{row.built_at:%Y-%m-%d %H:%M} UTC, over {RETENTION.days} days ago"
            ),
        )
        for row in rows
        if row.id not in keep and _is_idle(row, cutoff)
    ]


def retire_idle_partitions(session: Session, violations: Sequence[Violation]) -> int:
    """Delete each partition still idle and still not its workspace's newest."""
    retired = 0
    for violation in violations:
        row = session.get(SymbolMapPartition, violation.subject_id)
        if row is None:
            continue
        # The world may have moved since detection: a run may have refreshed it,
        # or the newer partition it lost to may have been retired.
        siblings = session.exec(
            select(SymbolMapPartition).where(SymbolMapPartition.workspace_id == row.workspace_id)
        ).all()
        if row.id in _newest_per_workspace(siblings) or not _is_idle(row, utcnow() - RETENTION):
            continue
        delete_partition(session, row)
        retired += 1
    return retired


IDLE_SYMBOL_MAP_PARTITIONS_RETIRE = Invariant(
    name="idle_symbol_map_partitions_retire",
    ticket="lg-workflow-integrity-3070",
    statement=(
        "no symbol map partition outlives three days without a refresh, "
        "except each workspace's newest"
    ),
    detect=idle_partitions,
    repair=retire_idle_partitions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 8),
    expected_because=(
        "every new worktree is seeded with a full copy of its ancestor's map and "
        "ticket worktrees stay on disk after their work lands, so a checkout goes "
        "idle without anything writing to say so"
    ),
)
