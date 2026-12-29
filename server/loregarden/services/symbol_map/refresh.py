"""Keeping one checkout's map current without rebuilding it.

The writer 281 did not ship. `build_symbol_map` re-reads every tracked path;
this re-reads only what moved since the sha the partition already carries, so
a dispatch into a worktree pays for its diff rather than for the repository.

**Why this module reads no mtime, and must not start.** The reference engine
this ticket surveyed tests mtime plus size in its indexer and SIZE ONLY in its
reader, "because a fresh worktree checkout restamps every mtime and would
otherwise read as fully unindexed". We run many worktrees off one checkout and
cut a new one per ticket, so an mtime-based freshness check at run entry would
report a whole-repository rebuild every single time a worktree is created —
which is the failure this ticket exists to avoid, arriving by the back door.
Our oracle is git shas plus `checkout_identity`, and we read mtime NOWHERE on
either side, so the trap is structurally unreachable rather than merely
avoided — and a test greps this package for the modification-time spellings so
it stays that way. The natural optimisation a later ticket reaches for is a
`stat()` on each file and a comparison of its modification time; that is the
change that reintroduces the bug, and this paragraph is here because that
author will be standing in this file. Git's own content hashing is already the
confirm-by-hash step, and `content_hash` is reserved for
lg-code-knowledge-368.

**The three windows, and the stamp.** A refresh stamps `refresh_started_at`
and commits, analyses outside any transaction, then writes in one short
transaction that clears the stamp. SQLite serializes writers, so holding a
write transaction across the analysis pass would block every unrelated
orchestration write for as long as parsing takes. A failure in ANY of the
three windows has to clear the stamp: one nothing clears pins every later read
of that checkout at `Freshness.BUILDING` forever, while every test about a
successful refresh still passes.

`refresh_symbol_map` raises, so the failures are testable.
`refresh_at_run_entry` never does, because a stale or missing map degrades its
consumers to live grep — the designed fallback, and strictly better than
blocking a stage.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta, timezone
from pathlib import Path
from time import perf_counter

from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_enums import (
    ChangedPathsOutcome,
    ParseStatus,
    RefreshFailure,
)
from loregarden.models.domain.symbol_map_tables import SymbolMapPartition
from loregarden.services import derived_index_generation
from loregarden.services.symbol_map import sources, store
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.freshness import partition_for
from loregarden.services.worktree_snapshot import TreeSnapshot
from pydantic import BaseModel, ConfigDict
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: What a cold build is expected to cost, in milliseconds. Exceeding it
#: changes only what the run-log line (lg-code-knowledge-2731) prints: this
#: budget never blocks, delays or fails a dispatch.
COLD_BUILD_BUDGET_MS = 10_000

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

#: How many mapped checkouts a cold start asks git about before giving up and
#: building. Each probe is a `merge-base` process, and this workspace has ~102
#: live worktrees; probing all of them would trade the full build this is
#: meant to avoid for a hundred processes. Ordered newest first, because the
#: partition built most recently is the likeliest ancestor of a worktree cut
#: minutes ago. Finding no ancestor is not a wrong answer — it is a full
#: build, which is exactly what happens today.
_SEED_CANDIDATE_LIMIT = 5

#: Copying an ancestor's file rows, as one statement rather than as Python
#: objects, so the package keeps exactly one place that mints a file row from
#: an extraction. The symbols are not copied at all: the new rows name the
#: ancestor's contents, which is the whole saving — a seeded worktree used to
#: carry its own copy of every symbol row. File ids are minted fresh: reusing
#: the ancestor's would put two partitions' files under one primary key.
#:
#: The column list is written TWICE in one string, and the two halves must
#: stay in the same ORDER as well as hold the same names: a column appended to
#: one half and inserted mid-list in the other copies a value into the wrong
#: column with no error anywhere. `semantic_content_id` is CARRIED, not minted
#: — a seeded row keeps the watermark the expensive pass paid for, beside the
#: `content_id` it was paired with. Dropping it would strip that work;
#: stamping `content_id` into it would mark every seeded row semantically
#: fresh for work nobody did in this checkout.
_SEED_FILES_SQL = (
    "INSERT INTO symbol_map_checkout_files "
    "(id, partition_id, path, content_id, semantic_content_id, indexed_sha, index_built_at) "
    "SELECT lower(hex(randomblob(16))), ?, path, content_id, semantic_content_id, "
    "indexed_sha, index_built_at "
    "FROM symbol_map_checkout_files WHERE partition_id = ?"
)


class RefreshReport(BaseModel):
    """What one refresh actually did, including when it declined.

    Follows `GateRunResult(ok=False, …)`: the failure is a value on the result
    rather than an exception the caller must catch, and `reason` is a closed
    enum rather than an exception class name or a traceback string that no
    consumer could branch on.
    """

    model_config = ConfigDict(frozen=True)

    ok: bool
    reason: RefreshFailure | None
    files_reanalyzed: int
    files_deleted: int
    files_behind: int
    elapsed_ms: int
    head_sha: str
    checkout_root: str
    #: True when this checkout had no partition at all when the refresh began.
    cold: bool
    #: True when that cold start copied an ancestor partition's rows rather
    #: than parsing the whole tree.
    seeded: bool
    #: How many paths THIS pass extracted and failed to parse. No default, on
    #: purpose and like `MapStatus.coverage` and `.indexed_sha`: every arm that
    #: mints a report has to state the count, because a default lets an arm
    #: nobody decided inherit a claim it never measured. `0` and absent are
    #: different claims — none failed, versus nobody counted — and before
    #: lg-code-knowledge-1146 an incremental pass of 14 changed paths where 12
    #: failed reported `ok=True, files_reanalyzed=14` and nothing else, while
    #: `BuildReport` beside it had counted them since the first build.
    parse_failures: int


def _elapsed_ms(started: float) -> int:
    return max(0, int((perf_counter() - started) * 1000))


def _clear_refresh_stamp(session: Session, partition_id: str) -> None:
    """Clear the BUILDING stamp on a partition, from any session state.

    The rollback first is not tidiness: this runs on a failure path, the
    Session belongs to the dispatch that is still going to write run rows
    through it, and a Session left in pending-rollback raises on the next
    write — so a bookkeeping failure would become the outcome of the work it
    was only supposed to describe.
    """
    session.rollback()
    session.execute(
        update(SymbolMapPartition)
        .where(SymbolMapPartition.id == partition_id)
        .values(refresh_started_at=None)
    )
    session.commit()


def _ancestor_partition(
    session: Session, workspace_id: str, repo_root: Path, head: str
) -> SymbolMapPartition | None:
    """A partition of THIS workspace whose sha this checkout descends from.

    Scoped by workspace as well as by ancestry: `symbol_map_partitions` is
    keyed by both, and a seed that searched on the commit alone would hand one
    workspace another's map — two maps of the same files, so nothing about the
    result looks wrong until a workspace that was never built answers a query.

    A candidate a LIVE refresh is writing is skipped: its rows are a
    generation in progress, and the whole point of the stamp is that nothing
    serves one as complete. A stamp past `INTERRUPTED_REFRESH_AFTER` is not
    that — its writer is gone and nothing else clears it, and the blanket
    `refresh_started_at IS NULL` filter this replaces made such a partition
    unseedable forever. `idle_partitions` keeps each workspace's NEWEST
    partition whatever its age, so a pinned newest partition used to be kept
    for good AND never seeded from, and every new worktree in that workspace
    paid a cold build. A seed reads only COMMITTED rows, so copying from one
    is exactly as consistent as copying from any unpinned ancestor.

    A candidate at another `index_generation` is skipped too. Copying it would
    propagate a generation this build does not know into a brand-new partition
    that then needs a full build anyway — and a seed that copied those rows
    while stamping the CURRENT generation on the new partition would launder
    them outright.
    """
    identity = identify(repo_root)
    candidates = session.exec(
        select(SymbolMapPartition)
        .where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity != identity,
            SymbolMapPartition.index_generation
            == derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION,
        )
        .order_by(SymbolMapPartition.built_at.desc())
        .limit(_SEED_CANDIDATE_LIMIT)
    ).all()
    for candidate in candidates:
        if _is_being_written(candidate):
            continue
        if candidate.head_sha and sources.is_ancestor(repo_root, candidate.head_sha, head):
            return candidate
    return None


def stamp_age(partition: SymbolMapPartition) -> timedelta | None:
    """How long this partition's BUILDING stamp has stood, or None if unstamped.

    The stored value reads back naive because SQLAlchemy's SQLite `DateTime`
    drops tzinfo on write; it is UTC either way.
    """
    stamped_at = partition.refresh_started_at
    if stamped_at is None:
        return None
    if stamped_at.tzinfo is None:
        stamped_at = stamped_at.replace(tzinfo=timezone.utc)
    return utcnow() - stamped_at


def _is_being_written(partition: SymbolMapPartition) -> bool:
    """Whether a LIVE writer holds this partition, as far as the stamp can say."""
    age = stamp_age(partition)
    return age is not None and age < INTERRUPTED_REFRESH_AFTER


def head_of(repo_root: Path, tree: TreeSnapshot | None) -> str:
    """HEAD, from the caller's snapshot when it is a reading of THIS root.

    The executor has already run one `git status --porcelain=v2 --branch`
    immediately before the refresh and nothing mutates the tree in between, so
    the sha is in the caller's hand. Asking git again is a second process on
    every dispatch for an answer already given — which is the duplication
    `worktree_snapshot` exists to remove.

    The root is compared because a snapshot is a reading of one tree; a
    snapshot of another checkout would stamp this map with a sha it never had.
    """
    if (
        tree is not None
        and tree.head_sha
        and os.path.realpath(tree.repo_root) == os.path.realpath(repo_root)
    ):
        return tree.head_sha
    return sources.head_sha(repo_root)


def seed_from_ancestor(
    session: Session, workspace_id: str, repo_root: Path, head: str
) -> SymbolMapPartition | None:
    """Give a cold checkout an ancestor's rows, or None if there is no ancestor.

    Not an optimisation in practice: `symbol_map_partitions` held zero rows in
    production against ~94 live worktrees, worktrees are cut per ticket, and a
    cold full build measured 7.9 s on this repository. Without this the common
    path is the slow path.

    The new partition carries THIS checkout's identity and root and the
    ANCESTOR's sha — never this checkout's HEAD, which would claim to describe
    a tree nothing has read. The incremental pass that follows advances it.
    """
    ancestor = _ancestor_partition(session, workspace_id, repo_root, head)
    if ancestor is None:
        return None
    seeded = SymbolMapPartition(
        workspace_id=workspace_id,
        checkout_identity=identify(repo_root),
        checkout_root=os.path.realpath(repo_root),
        head_sha=ancestor.head_sha,
        built_at=utcnow(),
        # Stamped here as well as in `apply_extractions`, because this site
        # mints a partition row in Python and nothing has applied an
        # extraction to it yet: an unstamped seed would read NO_PARTITION and
        # the cold start this function exists to avoid would happen anyway.
        # Safe because `_ancestor_partition` only ever returns a candidate
        # already at this generation, so the rows copied below were written
        # under the rules the stamp claims.
        index_generation=derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION,
    )
    session.add(seeded)
    session.flush()
    connection = session.connection()
    connection.exec_driver_sql(_SEED_FILES_SQL, (seeded.id, ancestor.id))
    session.commit()
    return seeded


def _full_build(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    *,
    started: float,
    cold: bool,
) -> RefreshReport:
    report = store.build_symbol_map(session, workspace_id, repo_root)
    return RefreshReport(
        ok=True,
        reason=None,
        files_reanalyzed=report.files_seen,
        files_deleted=0,
        files_behind=0,
        elapsed_ms=_elapsed_ms(started),
        head_sha=report.head_sha,
        checkout_root=os.path.realpath(repo_root),
        cold=cold,
        seeded=False,
        parse_failures=report.parse_failures,
    )


def _declined(
    reason: RefreshFailure,
    *,
    started: float,
    repo_root: Path,
    head_sha: str = "",
) -> RefreshReport:
    return RefreshReport(
        ok=False,
        reason=reason,
        files_reanalyzed=0,
        files_deleted=0,
        files_behind=0,
        elapsed_ms=_elapsed_ms(started),
        head_sha=head_sha,
        checkout_root=os.path.realpath(repo_root),
        cold=False,
        seeded=False,
        # Nothing was extracted, so nothing failed to parse. Stated rather
        # than defaulted: this is the arm a default would have decided for us.
        parse_failures=0,
    )


def _reload(session: Session, partition_id: str) -> SymbolMapPartition:
    partition = session.get(SymbolMapPartition, partition_id)
    if partition is None:  # pragma: no cover - the row was stamped moments ago
        raise RuntimeError(f"symbol map partition {partition_id} disappeared mid-refresh")
    return partition


def _classify_an_interrupted_refresh(partition: SymbolMapPartition) -> None:
    """Say what the stamp this pass is about to overwrite actually was.

    The next writer classifies the orphan; it is never a clean start. Today's
    behaviour is to overwrite the stamp in silence, so a generation that may
    have landed is recorded nowhere, the map ends up correct, and every
    existing refresh test stays green — which is why this is the defect rather
    than a nicety.

    `warning` and not `info`: `debug` and `info` sit below the default handler
    level, so a failure reported there is reported nowhere. A stamp INSIDE the
    window is an ordinary concurrent refresh and is not reported at all —
    warning on every parallel dispatch would be a run log nobody reads, which
    is a silent failure wearing the opposite costume.

    Reads only. Starting a refresh, clearing a row or dropping a content here
    would make the liveness window's length something that costs data when it
    is wrong, instead of recovery latency.
    """
    age = stamp_age(partition)
    if age is None or age < INTERRUPTED_REFRESH_AFTER:
        return
    logger.warning(
        "symbol map partition %s was left building %.0f s ago by a refresh that never "
        "finished: an interrupted generation holding %s, re-stamped by this pass",
        partition.id,
        age.total_seconds(),
        f"the sha {partition.head_sha}" if partition.head_sha else "no sha",
    )


def _stamp_building(session: Session, partition: SymbolMapPartition) -> tuple[str, str]:
    """Mark the partition as being written, and hand back what the pass needs.

    The attributes are read back into plain values BEFORE the analysis pass,
    and the read transaction is closed behind them, because a lazy attribute
    load inside that pass would re-open a transaction and break the one
    property AC4 pins.
    """
    partition.refresh_started_at = utcnow()
    session.add(partition)
    session.commit()
    partition = _reload(session, partition.id)
    identifiers = (partition.id, partition.head_sha)
    session.commit()
    return identifiers


def refresh_symbol_map(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    tree: TreeSnapshot | None = None,
) -> RefreshReport:
    """Bring this checkout's map up to the tree it is standing on. Raises.

    The testable core: a single function that both did the work and swallowed
    every failure could not be tested for the failures it swallowed.
    """
    store.require_a_new_enough_interpreter()
    started = perf_counter()

    partition = partition_for(session, workspace_id, repo_root)
    cold = partition is None
    seeded = False
    if partition is None:
        partition = seed_from_ancestor(session, workspace_id, repo_root, head_of(repo_root, tree))
        seeded = partition is not None
        if partition is None:
            return _full_build(session, workspace_id, repo_root, started=started, cold=True)
    elif partition.index_generation != derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION:
        # A FULL build, never the incremental arm — the same shape
        # `ChangedPathsOutcome.BASE_UNUSABLE` already takes. An incremental
        # pass rewrites only git's changed set, so with nothing changed it
        # would re-mint zero rows and re-stamp the current generation over
        # rows nobody re-read, laundering the old generation as current.
        return _full_build(session, workspace_id, repo_root, started=started, cold=cold)

    _classify_an_interrupted_refresh(partition)
    partition_id, base_sha = _stamp_building(session, partition)
    try:
        return _refresh_from(
            session,
            workspace_id,
            repo_root,
            tree=tree,
            partition_id=partition_id,
            base_sha=base_sha,
            started=started,
            cold=cold,
            seeded=seeded,
        )
    except BaseException:
        # Window one or two died, or the write did. Either way the stamp has
        # to go: a partition left BUILDING is a map that reads as permanently
        # untrustworthy, and nothing else in this package would ever clear it.
        _clear_refresh_stamp(session, partition_id)
        raise


def _refresh_from(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    *,
    tree: TreeSnapshot | None,
    partition_id: str,
    base_sha: str,
    started: float,
    cold: bool,
    seeded: bool,
) -> RefreshReport:
    delta = sources.changed_paths(repo_root, base_sha, tree=tree)
    if delta.outcome is ChangedPathsOutcome.GIT_FAILED:
        # The stored sha is left EXACTLY as it was. Re-stamping it here would
        # turn a recoverable staleness into a map that answers MATCHES with
        # every line number wrong, and the grep fallback would never fire.
        _clear_refresh_stamp(session, partition_id)
        return _declined(
            RefreshFailure.GIT_FAILED,
            started=started,
            repo_root=repo_root,
            head_sha=base_sha,
        )
    if delta.outcome is ChangedPathsOutcome.BASE_UNUSABLE:
        # Routine rather than exotic: a force-push, a squash-merge, a gc or a
        # copied database all leave a sha this checkout cannot resolve. A full
        # rebuild re-stamps a sha that has actually been read.
        _clear_refresh_stamp(session, partition_id)
        return _full_build(session, workspace_id, repo_root, started=started, cold=cold)

    sha = head_of(repo_root, tree)
    # The retry set, BESIDE git's changed set (lg-code-knowledge-1146,
    # criterion 6). Withholding the watermark on a failed extraction is not by
    # itself a retry: this pass selects from a git diff, and a path whose last
    # read failed is not named by one unless git happens to see it move. A
    # symlink whose target landed in a commit that did not touch the link is
    # the case — it stays broken in the index forever at that sha otherwise.
    # `- delta.deleted` because a path this pass is removing is not a path to
    # go and re-read.
    retried = store.parse_failed_paths(session, partition_id) - set(delta.deleted)
    # And the read transaction that SELECT opened is closed again before the
    # pass, for the same reason `_stamp_building` commits twice: SQLite
    # serializes writers, and a transaction held across the analysis blocks
    # every unrelated orchestration write for as long as parsing takes
    # (pinned by `test_extraction_runs_with_no_open_transaction`).
    session.commit()
    # Window two: every changed path is parsed with NO transaction open.
    # Reached through the module attribute rather than through a bound import,
    # so the seam stays observable and the extractor stays shared.
    extractions = [
        (path, store.extraction_for(repo_root, path))
        for path in sorted(set(delta.changed) | retried)
    ]

    # Window three: one short transaction. Even when nothing changed, the sha
    # and `built_at` advance and the stamp clears — and no file row is touched,
    # because a commit that moved HEAD without moving a source is not a reason
    # to re-mint a whole checkout's rows.
    partition = _reload(session, partition_id)
    store.apply_extractions(
        session,
        partition,
        extractions,
        deleted=delta.deleted,
        sha=sha,
        stamped_at=utcnow(),
    )
    return RefreshReport(
        ok=True,
        reason=None,
        files_reanalyzed=len(extractions),
        files_deleted=len(delta.deleted),
        #: How far behind the map was when this pass started — the number the
        #: run-log line reports, and 0 once there was nothing to do.
        files_behind=len(delta.changed | delta.deleted),
        elapsed_ms=_elapsed_ms(started),
        head_sha=sha,
        checkout_root=os.path.realpath(repo_root),
        cold=cold,
        seeded=seeded,
        parse_failures=sum(
            1
            for _, extraction in extractions
            if extraction.parse_status is ParseStatus.PARSE_FAILED
        ),
    )


def refresh_at_run_entry(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    tree: TreeSnapshot | None = None,
) -> RefreshReport:
    """Refresh at a dispatch, and never fail the dispatch. Raises nothing.

    The only place in this package a broad catch is allowed, and it is not
    silent: the failure is a value on the report, and it is logged ONCE at
    `warning` — `debug` and `info` sit below the default handler level, so a
    failure reported there is reported nowhere, and a per-file warning on a
    cold repository would be 3,479 lines in a run log.
    """
    started = perf_counter()
    try:
        report = _refresh_conceding_a_lost_cold_start(session, workspace_id, repo_root, tree)
    except sources.UnbornHeadError as exc:
        return _warned(
            session, RefreshFailure.UNBORN_HEAD, exc, started=started, repo_root=repo_root
        )
    except store.InterpreterTooOldError as exc:
        return _warned(
            session, RefreshFailure.INTERPRETER_TOO_OLD, exc, started=started, repo_root=repo_root
        )
    except Exception as exc:  # noqa: BLE001 - the degrade path; reported, never swallowed
        return _warned(
            session, RefreshFailure.UNEXPECTED, exc, started=started, repo_root=repo_root
        )
    if not report.ok:
        logger.warning(
            "symbol map refresh declined in %s (%s); reads degrade to live grep",
            repo_root,
            report.reason.value if report.reason else RefreshFailure.UNEXPECTED.value,
        )
    return report


def _refresh_conceding_a_lost_cold_start(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    tree: TreeSnapshot | None,
) -> RefreshReport:
    """Refresh, and once more if a concurrent refresh created the partition first.

    Two members of a parallel stage dispatch into one checkout at the same
    moment: both find no partition, both build one, and the second insert
    meets the first's row on UNIQUE(workspace_id, checkout_identity). The
    loser wanted exactly the partition the winner made, so the collision is
    transient: roll back and refresh again, which finds it. A second collision
    is not that race, and is raised to the degrade path like any failure.
    """
    try:
        return refresh_symbol_map(session, workspace_id, repo_root, tree=tree)
    except IntegrityError:
        session.rollback()
    return refresh_symbol_map(session, workspace_id, repo_root, tree=tree)


def _warned(
    session: Session,
    reason: RefreshFailure,
    exc: BaseException,
    *,
    started: float,
    repo_root: Path,
) -> RefreshReport:
    """Report a failed refresh, and hand the caller back a session it can write.

    The session is the dispatch's, and it goes on to write the run's own rows.
    A failed flush leaves it in pending-rollback, where every one of those
    writes raises: the run never records its outcome, and a parallel stage's
    member is then failed as an orphan of its finished orchestration. The warm
    path's `_clear_refresh_stamp` already rolls back for this reason; a cold
    start has no stamp to clear, so the rollback is here, where every failure
    passes. Nothing is lost: the refresh commits its own work as it goes.
    """
    session.rollback()
    logger.warning(
        "symbol map refresh failed in %s (%s): %s; reads degrade to live grep",
        repo_root,
        reason.value,
        exc,
    )
    return _declined(reason, started=started, repo_root=repo_root)
