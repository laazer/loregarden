"""Retiring a partition whose checkout is gone (lg-code-knowledge-281).

The detector, its repair and the `Invariant(...)` entry naming them live here;
`services/invariant_registry.py` lists that entry in `INVARIANTS`.

Registered EXPECTED with a repair rather than report-only. A report-only
invariant reports every violation on every pass forever, because nothing else
clears it, and this machine retires ephemeral checkouts constantly — that is
a backlog-finding firehose, not a safety measure.

Two refusals, both deliberate. If NO registered partition resolves to a
present directory, or if the filesystem will not answer about any one of
them, the whole pass refuses and records one finding instead of deleting
anything. An unmounted volume and a database opened on the wrong host both
look exactly like "every checkout is gone", and repairing on that reading
deletes every map there is. "Nothing to judge" and "I could not tell" are
different answers and a detector that collapses them means nothing when it
passes.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from loregarden.models.domain import InvariantReentry
from loregarden.models.domain.symbol_map_tables import SymbolMapFile, SymbolMapPartition
from loregarden.services.directory_release import DirectoryState, directory_state
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.symbol_map import contents
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The subject a refusal is filed against. Never a partition id, so a repair
#: handed a refusal finds nothing of its own to act on and deletes nothing.
REFUSAL_SUBJECT = "symbol-map-partition-sweep"


def _refusal(detail: str) -> list[Violation]:
    """Build the one refusal finding, and record its reason where a person
    reads it.

    The log belongs HERE and not at the two call sites (AC6.6). An
    EXPECTED-with-repair invariant whose repair declines emits only
    "repaired 0 of N" from `services/invariants.py`, so the reason a pass
    refused is written nowhere else; putting it in the helper also means the
    next refusal arm anyone adds cannot ship silent. The word "refused" is
    load-bearing: `retire_orphaned_partitions` warns from this same logger
    when it KEEPS a row it could not recheck, and that is an ordinary pass,
    not a refusal.
    """
    reason = f"refused this pass: {detail}"
    logger.warning("Symbol map partition sweep %s", reason)
    return [
        Violation(
            subject_id=REFUSAL_SUBJECT,
            ticket_id=None,
            entered_at=None,
            detail=reason,
        )
    ]


def orphaned_partitions(session: Session) -> list[Violation]:
    """Partitions whose recorded checkout is not there any more.

    Enumerated from `symbol_map_partitions` and never from the rows that
    would be deleted, so a partition whose file rows are already gone is
    still judged.
    """
    rows = session.exec(select(SymbolMapPartition).order_by(SymbolMapPartition.id)).all()
    if not rows:
        # Nothing registered is not the same as nothing resolving: there is
        # no population to judge, so there is no finding either.
        return []

    absent: list[SymbolMapPartition] = []
    present = 0
    for row in rows:
        try:
            state = directory_state(row.checkout_root)
        except OSError as exc:
            # No log here: `_refusal` records it. Two records for one event
            # is the regression this placement exists to prevent.
            return _refusal(f"the filesystem would not answer for {row.checkout_root!r} ({exc})")
        if state is DirectoryState.ABSENT:
            absent.append(row)
        else:
            present += 1

    if present == 0 and len(rows) > 1:
        # A mass disappearance, which is what an unmounted volume or a database
        # opened on another host looks like — repairing on that reading deletes
        # every map there is. The "more than one" is load-bearing: with a single
        # registered partition, "all of them are absent" and "this one is
        # absent" are the same observation and carry no extra signal, and the
        # one absent checkout is the ordinary case this invariant exists for.
        return _refusal(
            f"all {len(rows)} registered checkouts resolved absent at once, which is what "
            "an unmounted volume or a database opened on another host looks like"
        )

    return [
        Violation(
            subject_id=row.id,
            ticket_id=None,
            entered_at=(row.built_at.replace(tzinfo=UTC) if row.built_at is not None else None),
            detail=(
                f"symbol map partition {row.checkout_identity} records checkout "
                f"{row.checkout_root}, which is not there any more"
            ),
        )
        for row in absent
    ]


def retire_orphaned_partitions(session: Session, violations: Sequence[Violation]) -> int:
    """Delete each confirmed orphan. Returns how many partitions were retired.

    Acts only on the violations it is handed — a repair that re-enumerates
    would delete on a pass that found nothing, the refusal path included.
    Each partition is its own transaction, symbol rows first, then file rows,
    then the partition row LAST, so an interrupted repair never leaves rows
    pointing at a partition that is gone.
    """
    retired = 0
    for violation in violations:
        if violation.subject_id == REFUSAL_SUBJECT:
            continue
        row = session.get(SymbolMapPartition, violation.subject_id)
        if row is None:
            continue
        try:
            # The world may have moved between detect and repair.
            if directory_state(row.checkout_root) is not DirectoryState.ABSENT:
                continue
        except OSError:
            logger.warning(
                "Symbol map partition %s at %s: the filesystem would not say whether it "
                "is there, so it is kept",
                row.id,
                row.checkout_root,
                exc_info=True,
            )
            continue
        delete_partition(session, row)
        retired += 1
    return retired


def delete_partition(session: Session, row: SymbolMapPartition) -> None:
    """Delete one partition in its own transaction: file rows first, then the
    contents only it named, then the partition row LAST, so an interrupted
    delete never leaves rows pointing at a partition that is gone."""
    released = contents.release_files(session, SymbolMapFile.partition_id == row.id)
    contents.drop_unreferenced(session, released)
    session.delete(row)
    session.commit()


# -- the pinned BUILDING stamp (lg-code-knowledge-1149) ------------------------


def pinned_building_partitions(session: Session) -> list[Violation]:
    """Every partition whose `refresh_started_at` outlived the writer that set it.

    `refresh._stamp_building` stamps before the analysis pass and the stamp is
    cleared by the transaction that publishes the rows, or by
    `refresh_symbol_map`'s `except BaseException` — which a SIGKILL skips.
    Nothing else in the package clears it, so that checkout reads an
    interruption verdict until a refresh runs there again, and
    `idle_partitions` keeps each workspace's newest partition whatever its
    age. This is the detector for the stamp nobody came back for.

    Keyed on the stamp's AGE and never on its presence: a stamp inside
    `INTERRUPTED_REFRESH_AFTER` is an ordinary concurrent refresh, and on a
    box running parallel stage dispatch a detector that named every one of
    those would file a DEFECT bug per pass for healthy work.

    `entered_at` is the stamp's own time, which is exactly when the row
    entered the state — so backlog and re-entry are judged against the fact
    rather than against an unrelated `updated_at`.
    """
    # Imported here rather than at module scope: `refresh` imports this
    # module's package siblings, and the window belongs beside the writer that
    # sets the stamp, not beside the detector that reads it.
    from loregarden.services.symbol_map.refresh import INTERRUPTED_REFRESH_AFTER, stamp_age

    rows = session.exec(select(SymbolMapPartition).order_by(SymbolMapPartition.id)).all()
    if not rows:
        return []

    stale: list[tuple[SymbolMapPartition, timedelta]] = []
    for row in rows:
        age = stamp_age(row)
        if age is not None and age >= INTERRUPTED_REFRESH_AFTER:
            stale.append((row, age))

    if len(rows) > 1 and len(stale) == len(rows):
        # The same refusal rule `orphaned_partitions` applies to a mass
        # disappearance. A clock that jumped forward, or a database opened on
        # another host, makes every stamp look stale at once — and that is a
        # statement about the clock, not about any writer, so reporting it as
        # N separate DEFECT violations is the firehose the rule exists to stop.
        return _refusal(
            f"all {len(rows)} registered partitions read as stamped past the liveness "
            "window at once, which is what a clock that jumped forward or a database "
            "opened on another host looks like"
        )

    return [
        Violation(
            subject_id=row.id,
            ticket_id=None,
            entered_at=_stamped_at_utc(row),
            detail=(
                f"symbol map partition {row.checkout_identity} has been marked as having a "
                f"refresh in progress for {age.total_seconds():.0f} s, which is past the "
                "liveness window: the refresh that stamped it never finished"
            ),
        )
        for row, age in stale
    ]


def _stamped_at_utc(row: SymbolMapPartition) -> datetime | None:
    stamped_at = row.refresh_started_at
    if stamped_at is None:  # pragma: no cover - the caller only passes stamped rows
        return None
    return stamped_at if stamped_at.tzinfo is not None else stamped_at.replace(tzinfo=UTC)


def release_pinned_building_partitions(session: Session, violations: Sequence[Violation]) -> int:
    """Clear the stamp on each confirmed pin. Returns how many were released.

    It clears the STAMP and nothing else. `delete_partition` is right there in
    this module and is the wrong tool: the partition very likely holds a
    complete committed generation — possibly its workspace's only seed — and
    deleting it would make every "no longer pinned" assertion pass while
    costing every checkout in that workspace a cold build. No file row is
    removed, no content is dropped, and `head_sha` is left exactly as it was,
    so the next read compares against the same commit it always would have.

    Each subject is re-judged first. The world moves between detect and
    repair, and a refresh that started thirty seconds ago owns that stamp —
    clearing it would hand the next reader a half-written index as complete,
    which is the failure `refresh_started_at` exists to prevent, reintroduced
    by its own repair.
    """
    from loregarden.services.symbol_map.refresh import INTERRUPTED_REFRESH_AFTER, stamp_age

    released = 0
    for violation in violations:
        if violation.subject_id == REFUSAL_SUBJECT:
            continue
        row = session.get(SymbolMapPartition, violation.subject_id)
        if row is None:
            continue
        session.refresh(row)
        age = stamp_age(row)
        if age is None or age < INTERRUPTED_REFRESH_AFTER:
            continue
        row.refresh_started_at = None
        session.add(row)
        released += 1
    session.commit()
    return released


NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING = Invariant(
    name="no_symbol_map_partition_is_pinned_building",
    ticket="lg-code-knowledge-1149",
    statement=(
        "no symbol map partition is marked as having a refresh in progress for longer "
        "than the liveness window"
    ),
    detect=pinned_building_partitions,
    repair=release_pinned_building_partitions,
    # DEFECT and not EXPECTED: nothing legitimate enters this state. A refresh
    # that is killed outright is a writer whose guard did not run, which is a
    # defect in the guard and not the world behaving normally — unlike an
    # ephemeral checkout being removed, which no writer can prevent.
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 29),
    prevented_by=(
        "server/tests/test_symbol_map_interrupted_refresh.py::"
        "test_every_writer_of_the_refresh_stamp_is_enumerated"
    ),
)


ORPHANED_SYMBOL_MAP_PARTITION = Invariant(
    name="orphaned_symbol_map_partition",
    ticket="lg-code-knowledge-281",
    statement="no symbol map partition records a checkout that is not on disk",
    detect=orphaned_partitions,
    repair=retire_orphaned_partitions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 17),
    expected_because=(
        "a partition is keyed to one checkout and this machine retires checkouts "
        "constantly — a ticket worktree is removed when its work lands, outside the "
        "control plane, and no writer can guard against the directory going away"
    ),
)
