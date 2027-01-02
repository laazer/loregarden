"""The `TreePublishClaim` row: the landing lock, and which tree publishes are running.

One row per root, primary-keyed on it, taken by whatever is publishing that
tree and dropped when the publish ends however it ends.

Two things the row answers, and they are not the same question:

- **May I publish this tree at all, from any path, in any process?** The take
  (`write_claim`) answers it. Two landings of `lg-carry-product-817` ran a
  minute apart on 2026-12-15 and each cut its own publish commit; the loser was
  still verifying fifteen minutes later, holding this machine's one heavy slot
  ahead of the push that would have unblocked the same ticket, and had it passed
  it would have reset the PR's head to a tree with neither test fix
  (lg-milestone-that-3350). `tree_publish_scheduler._IN_FLIGHT` answers a
  different question — should another publish be queued *behind* this one, which
  is what feeds `_AGAIN` — and is in-process only, so it never saw the pair.
- **Would a restart lose work in flight?** The reload watcher
  (`self_improve_restart._in_flight_state`) counts this process's rows, so
  follow-main holds a reload for a publish as it does for a stage, and the boot
  (`tree_publish_scheduler.resume_interrupted_publishes`) takes every row left
  by a process that ended mid-publish.

The take is conditional, not a replace, and the primary key on ``root_id`` is
its one atomic moment: a read that found the tree free is already stale by the
time the insert runs, so two landings dispatched together both see "free" and
the loser's `IntegrityError` is the refusal, not an unwritable ledger. It is
also a *steal* when the holder's process is gone: a lock nothing can break
wedges a tree's publishes for good after one crash, which is strictly worse
than the state it guards against. The steal is logged at WARNING naming the
dead pid, never silent.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from uuid import uuid4

from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain import TreePublishClaim
from loregarden.models.domain.enums import utcnow
from sqlalchemy import delete as sql_delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: `ClaimHeld.pid` when the row was taken and dropped under every read, so no
#: process can be named. Never a real holder: POSIX gives no user process pid 0.
HOLDER_UNKNOWN = 0

#: Reads-then-inserts before the take gives up and refuses. The second attempt
#: is for the race the first lost: the row the winner inserted may already be
#: gone (its publish ended) or dead (it crashed), and both are takeable. A third
#: would be a retry loop on a lock, which is what the refusal is instead of.
_TAKE_ATTEMPTS = 2

_HELD_GUARD = threading.Lock()
#: Roots this process is publishing *right now*, each mapped to the landing
#: holding it, maintained by the take and the drop. The pid alone cannot answer
#: "is this row live": the pid on the row is the server's, and the server
#: outlives the publish, so a publish that ended without dropping its row
#: (`_release_the_tree`'s rollback arm, or a hard failure between the two)
#: leaves a row naming a process that is still alive. That row then refuses
#: every later landing of the tree `ok=True, skipped=True` for the life of the
#: server — observed on 2026-12-25, when nine `lg-carry-product-817` landings in
#: a row cut nothing and the pid they named was uvicorn. Inside this process the
#: question IS answerable, and this map is the answer.
#:
#: The VALUE answers the second question the pid cannot: *which* landing. Two
#: landings of one tree run in one process, and `os.getpid()` is true of both,
#: so a release guarded on the pid alone lets the landing that took nothing
#: delete the row of the landing that is publishing (lg-findings-triage-3591).
_HELD_HERE: dict[str, str] = {}

#: The landing running on this thread or task. A publish takes the claim and
#: drops it inside one `publish_and_settle` try/finally on one thread, so the
#: thread of execution IS the landing, and a context variable is how a callee
#: four frames down (`drop_claim`, `record_cut`) can ask which one called it
#: without every caller in between threading a token through.
_LANDING: ContextVar[str | None] = ContextVar("tree_publish_landing", default=None)


def _this_landing() -> str:
    """Identity of the landing running here, minted on first use and kept."""
    landing = _LANDING.get()
    if landing is None:
        landing = uuid4().hex
        _LANDING.set(landing)
    return landing


#: Roots whose take is running in this process *right now*, held from before the
#: row is written until the take has won or lost. `_HELD_HERE` cannot cover this
#: window: the row is readable by every other session the instant `_insert_claim`
#: commits, and the earliest its success can be recorded is after that commit
#: returns. A concurrent take in this same process, landing between the two,
#: reads a row naming this pid with nothing in `_HELD_HERE` — the exact signature
#: of the stale row above — and steals a claim whose publish is about to start.
#: Two landings of one ticket on two threads of one server process is not
#: hypothetical: it is the 2026-12-15 pair this lock was built for
#: (lg-milestone-that-3350), and it is the one race a window here reopens.
#:
#: Counted, not flagged. Every racing landing enters the window for the SAME
#: root and all but one leave it by losing the insert, so a set would have each
#: loser's exit discard the winner's marker on its way out — one actor clearing
#: another's record of its own work, which is this ticket's defect wearing a
#: third mask. Measured, not reasoned: 8 landings raced in one process handed
#: the tree to 3 of them under the set, about 1 run in 15.
_TAKING_HERE: dict[str, int] = {}


def _remember_held(root_id: str) -> None:
    """Record that the landing running here is the one publishing ``root_id``."""
    landing = _this_landing()
    with _HELD_GUARD:
        _HELD_HERE[root_id] = landing


def _forget_held(root_id: str) -> None:
    """Forget ``root_id``, but only if the landing running here is the one holding it.

    A landing that took nothing releases nothing — including the in-process
    record. Clearing another landing's marker is the same defect as deleting its
    row, one step quieter: the row survives, `claims_here` stops reporting a
    live publish to the reload watcher, and the next landing reads the row as
    stale and steals a tree that is still being published.
    """
    landing = _this_landing()
    with _HELD_GUARD:
        if _HELD_HERE.get(root_id) == landing:
            del _HELD_HERE[root_id]


def held_here(root_id: str) -> bool:
    """Whether a publish of ``root_id`` is running in THIS process, holding the claim."""
    with _HELD_GUARD:
        return root_id in _HELD_HERE


def _held_by_this_landing(root_id: str) -> bool:
    """Whether the claim on ``root_id`` was taken by the landing running here.

    The question every removal and rewrite of the row has to ask. `held_here` is
    the process-wide one, which is right for staleness and wrong for ownership.
    """
    landing = _this_landing()
    with _HELD_GUARD:
        return _HELD_HERE.get(root_id) == landing


def _ours(root_id: str) -> bool:
    """Whether this process is taking ``root_id``'s claim or already publishing it.

    The question `_holder_or_steal` asks, and a wider one than `held_here`: a row
    this process is in the middle of taking is no more stale than one it is
    publishing under. `held_here` stays the narrower answer because
    `claims_here` means work a restart would lose, which an unwritten row is not.
    """
    with _HELD_GUARD:
        return root_id in _HELD_HERE or root_id in _TAKING_HERE


@contextmanager
def _taking(root_id: str) -> Iterator[None]:
    """Say this process is taking ``root_id`` for as long as the take runs.

    Entered before the row is written and left only once the take has won or
    lost, so there is no instant at which the row is readable and this process
    is not claiming it: taking, then taking-and-held, then held. The exit is a
    `finally`, because a take that died between the two — the session needing a
    rollback, SQLite's one writer busy — would otherwise leave a marker no drop
    clears, which is the wedge this ticket closes wearing the opposite mask.
    """
    with _HELD_GUARD:
        _TAKING_HERE[root_id] = _TAKING_HERE.get(root_id, 0) + 1
    try:
        yield
    finally:
        with _HELD_GUARD:
            remaining = _TAKING_HERE.get(root_id, 0) - 1
            if remaining > 0:
                _TAKING_HERE[root_id] = remaining
            else:
                _TAKING_HERE.pop(root_id, None)


@dataclass(frozen=True)
class ClaimHeld:
    """Why a take was refused: who holds the tree's publish, and since when.

    Both facts, because either alone is unreadable. The pid is what a person
    runs `ps` on, and `started_at` is what tells a landing that began seconds
    ago from one that has been verifying for twelve minutes.
    """

    root_id: str
    pid: int
    started_at: datetime

    @property
    def detail(self) -> str:
        if self.pid == HOLDER_UNKNOWN:
            return (
                "a publish of this tree is running, and which process holds it could not be "
                "settled: the claim was taken and dropped again under every read. This landing "
                "cut nothing; the next landing on this tree publishes"
            )
        return (
            f"a publish of this tree is already running under pid {self.pid}, started "
            f"{self.started_at.isoformat(timespec='seconds')}; this landing cut nothing"
        )


def write_claim(session: Session, root_id: str, workspace_id: str) -> ClaimHeld | None:
    """Take the publish lock on ``root_id`` for this process. None when it is taken.

    Answers `ClaimHeld` when another live process holds it, having written
    nothing — the refusal's whole value is saying how long the holder has held
    it, and a take that stamps the row before refusing reports zero seconds
    every time.

    Losing the insert is a refusal too, not a failure: the read above it cannot
    be atomic with the write below it, and two landings of one ticket dispatched
    together both read "free". Reported as the holder the row names, never
    raised — the caller reads a raised `SQLAlchemyError` as "the ledger could
    not be written, publish anyway", which is this lock failing open on the one
    race it exists for.
    """
    for _ in range(_TAKE_ATTEMPTS):
        held = _holder_or_steal(session, root_id)
        if held is _Verdict.ROW_CHANGED:
            # The row this pass read was replaced before it could be stolen, so
            # nothing is known about who holds the tree now: read again rather
            # than insert against a row nobody here has looked at.
            continue
        if held is not None:
            return held
        if _insert_claim(session, root_id, workspace_id):
            return None
        # Another landing's take committed between our read and ours. Who holds
        # it now is the next pass's first question: that winner may already have
        # finished, or may have been a process that died holding it.
    logger.warning(
        "Refusing to publish %s: its claim was taken and dropped again under every one of %s "
        "reads, so no holder can be named. The next landing on this tree publishes",
        root_id,
        _TAKE_ATTEMPTS,
    )
    return ClaimHeld(root_id=root_id, pid=HOLDER_UNKNOWN, started_at=utcnow())


class _Verdict(Enum):
    """A take verdict that is neither a holder nor a free tree.

    `ROW_CHANGED`: the row the read decided on is no longer the row the key
    holds. Not `None` and not a `ClaimHeld`, because both of those would be
    asserting something about a row nobody looked at. The take reads again.
    """

    ROW_CHANGED = auto()


def _steal_the_row_that_was_read(session: Session, existing: TreePublishClaim) -> bool:
    """Delete ``existing`` itself, never whatever row now holds its key.

    The staleness decision is made on a row that was read; by the time the
    delete runs, a second landing can have stolen the same row, taken the tree
    and started publishing. `session.delete(existing)` emits `DELETE WHERE
    root_id = ?`, which matches that winner's row just as happily, so the repair
    path hands two landings one tree — the 2026-12-15 double publish
    (lg-milestone-that-3350) reached through the lock's own repair. Measured at
    16 threads on one pre-seeded stale row: 7 of 8 trials handed the tree to 4
    or 5 landings, against exactly 1 winner in 8 of 8 with no stale row.

    So the statement carries what was read — the holder and when it took the
    tree, which together name the row rather than the key — and False means some
    other landing changed it first. The instance is expunged either way: the
    identity map would otherwise answer the next read with the row that was
    just deleted, and refuse the replacement insert as a conflicting key.
    """
    deleted = session.connection().execute(
        sql_delete(TreePublishClaim).where(
            TreePublishClaim.root_id == existing.root_id,
            TreePublishClaim.server_pid == existing.server_pid,
            TreePublishClaim.started_at == existing.started_at,
        )
    )
    took_it = deleted.rowcount == 1
    session.commit()
    session.expunge(existing)
    return took_it


def _holder_or_steal(session: Session, root_id: str) -> ClaimHeld | _Verdict | None:
    """Who holds ``root_id``'s publish, None once the row is gone or stolen.

    `_Verdict.ROW_CHANGED` when a steal lost its row to another landing between
    the read and the delete, which is neither of the other two answers.
    """
    existing = session.get(TreePublishClaim, root_id)
    if existing is None:
        return None
    if existing.server_pid == os.getpid() and not _ours(root_id):
        logger.warning(
            "Stealing the publish claim on %s from this process (pid %s): it was taken %s and "
            "no publish of that tree is running here, so the row outlived its publish",
            root_id,
            existing.server_pid,
            existing.started_at.isoformat(timespec="seconds"),
        )
        return None if _steal_the_row_that_was_read(session, existing) else _Verdict.ROW_CHANGED
    if pid_alive(existing.server_pid):
        return ClaimHeld(root_id=root_id, pid=existing.server_pid, started_at=existing.started_at)
    logger.warning(
        "Stealing the publish claim on %s from pid %s, which is gone: it was taken %s and "
        "its publish ended without dropping it",
        root_id,
        existing.server_pid,
        existing.started_at.isoformat(timespec="seconds"),
    )
    return None if _steal_the_row_that_was_read(session, existing) else _Verdict.ROW_CHANGED


def _insert_claim(session: Session, root_id: str, workspace_id: str) -> bool:
    """Write this process's claim. False when another writer got there first.

    The rollback is not optional. A session left needing one raises
    `PendingRollbackError` from every later statement, and the next statement on
    this session is the `drop_claim` that releases the lock — so swallowing the
    lost race would also wedge the winner's own release (`_release_the_tree`).
    """
    with _taking(root_id):
        session.add(
            TreePublishClaim(root_id=root_id, workspace_id=workspace_id, server_pid=os.getpid())
        )
        try:
            session.commit()
        except IntegrityError as exc:
            # Rolled back BEFORE anything else runs, the log included: a handler
            # on this session would raise `PendingRollbackError` out of the one
            # call whose job is to make the failure visible.
            session.rollback()
            logger.warning(
                "Lost the race to take the publish claim on %s; re-reading who holds it now: %s",
                root_id,
                exc.orig,
            )
            return False
        # Inside the window still, so the root is never unclaimed between the
        # two: the take stops saying "taking" only once it says "held".
        _remember_held(root_id)
        return True


def record_cut(session: Session, root_id: str, *, leased: str | None, cut: str) -> None:
    """Record what the publish ref held before this publish cut, and what it cut.

    A publish running without a claim row (a direct `publish_tree` call, or a
    take that could not be written) records nothing: the row is the lock, and
    this is bookkeeping on it rather than a second record of its own. That test
    is ownership at the take, not the pid: an unlocked publish of a tree another
    landing HAS claimed shares this pid, and stamping its shas onto that row
    feeds the superseded-publish detector a cut the row's holder never made.

    ``leased`` is stored as it comes, None included, because None and ``""`` are
    not the same answer and the detector needs both: ``""`` is the ref genuinely
    absent, which every first publish of a tree finds and which IS comparable,
    and None is a read that failed, which is not. Collapsing None into ``""``
    named every healthy in-flight landing on a tree that had published before,
    and sent a person to kill a live verification.
    """
    if not _held_by_this_landing(root_id):
        return
    claim = session.get(TreePublishClaim, root_id)
    if claim is None or claim.server_pid != os.getpid():
        return
    claim.leased_publish_sha = leased
    claim.cut_sha = cut
    session.add(claim)
    session.commit()


def drop_claim(session: Session, root_id: str) -> None:
    """Forget this landing's claim on ``root_id``. Any other row is left where it is.

    Only the landing that took the row releases it. The pid cannot decide that:
    a live landing's row carries THIS pid, so a second landing of the same tree
    — `_take_the_tree`'s unlocked arm, which publishes when the ledger cannot be
    written and took nothing — ran this release in its own `finally` and deleted
    the publishing landing's row (lg-findings-triage-3591). The next landing
    then found no row and was handed a tree still being published.

    The in-process record is dropped whatever the database does, for the landing
    that owns it. A failed delete — the session needing a rollback, SQLite's one
    writer busy — leaves the row, and the row names a pid that is still alive;
    forgetting here is what lets the next landing recognise it as stale and
    steal it instead of being refused for the life of the server.
    """
    if not _held_by_this_landing(root_id):
        return
    try:
        claim = session.get(TreePublishClaim, root_id)
        if claim is not None and claim.server_pid == os.getpid():
            session.delete(claim)
            session.commit()
    finally:
        _forget_held(root_id)


def claims_here(session: Session) -> list[TreePublishClaim]:
    """The publishes running in this process, oldest first.

    A row carrying this pid is not enough: one a finished publish left behind
    names a process that is still alive, and the reload watcher reads this list
    as "work a restart would lose". A stale row would hold every reload for the
    life of the server, for a publish that ended.
    """
    rows = session.exec(
        select(TreePublishClaim)
        .where(TreePublishClaim.server_pid == os.getpid())
        .order_by(col(TreePublishClaim.started_at))
    ).all()
    return [row for row in rows if held_here(row.root_id)]


def all_claims(session: Session) -> list[TreePublishClaim]:
    """Every row, oldest first. At boot, before anything can publish, each is one a
    previous process left: a publish a restart cut short. The pid is not compared,
    since a new process can be handed the dead one's pid."""
    return list(
        session.exec(select(TreePublishClaim).order_by(col(TreePublishClaim.started_at))).all()
    )
