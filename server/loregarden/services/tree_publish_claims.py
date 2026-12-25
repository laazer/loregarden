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
from dataclasses import dataclass
from datetime import datetime

from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain import TreePublishClaim
from loregarden.models.domain.enums import utcnow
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
#: Roots this process is publishing *right now*, maintained by the take and the
#: drop. The pid alone cannot answer that: the pid on the row is the server's,
#: and the server outlives the publish, so a publish that ended without
#: dropping its row (`_release_the_tree`'s rollback arm, or a hard failure
#: between the two) leaves a row naming a process that is still alive. That row
#: then refuses every later landing of the tree `ok=True, skipped=True` for the
#: life of the server — observed on 2026-12-25, when nine `lg-carry-product-817`
#: landings in a row cut nothing and the pid they named was uvicorn. Inside this
#: process the question IS answerable, and this set is the answer.
_HELD_HERE: set[str] = set()


def _remember_held(root_id: str) -> None:
    with _HELD_GUARD:
        _HELD_HERE.add(root_id)


def _forget_held(root_id: str) -> None:
    with _HELD_GUARD:
        _HELD_HERE.discard(root_id)


def held_here(root_id: str) -> bool:
    """Whether a publish of ``root_id`` is running in THIS process, holding the claim."""
    with _HELD_GUARD:
        return root_id in _HELD_HERE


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


def _holder_or_steal(session: Session, root_id: str) -> ClaimHeld | None:
    """Who holds ``root_id``'s publish, or None once the row is gone or stolen."""
    existing = session.get(TreePublishClaim, root_id)
    if existing is None:
        return None
    if existing.server_pid == os.getpid() and not held_here(root_id):
        logger.warning(
            "Stealing the publish claim on %s from this process (pid %s): it was taken %s and "
            "no publish of that tree is running here, so the row outlived its publish",
            root_id,
            existing.server_pid,
            existing.started_at.isoformat(timespec="seconds"),
        )
        session.delete(existing)
        session.commit()
        return None
    if pid_alive(existing.server_pid):
        return ClaimHeld(root_id=root_id, pid=existing.server_pid, started_at=existing.started_at)
    logger.warning(
        "Stealing the publish claim on %s from pid %s, which is gone: it was taken %s and "
        "its publish ended without dropping it",
        root_id,
        existing.server_pid,
        existing.started_at.isoformat(timespec="seconds"),
    )
    session.delete(existing)
    session.commit()
    return None


def _insert_claim(session: Session, root_id: str, workspace_id: str) -> bool:
    """Write this process's claim. False when another writer got there first.

    The rollback is not optional. A session left needing one raises
    `PendingRollbackError` from every later statement, and the next statement on
    this session is the `drop_claim` that releases the lock — so swallowing the
    lost race would also wedge the winner's own release (`_release_the_tree`).
    """
    session.add(
        TreePublishClaim(root_id=root_id, workspace_id=workspace_id, server_pid=os.getpid())
    )
    try:
        session.commit()
    except IntegrityError as exc:
        # Rolled back BEFORE anything else runs, the log included: a handler on
        # this session would raise `PendingRollbackError` out of the one call
        # whose job is to make the failure visible.
        session.rollback()
        logger.warning(
            "Lost the race to take the publish claim on %s; re-reading who holds it now: %s",
            root_id,
            exc.orig,
        )
        return False
    _remember_held(root_id)
    return True


def record_cut(session: Session, root_id: str, *, leased: str | None, cut: str) -> None:
    """Record what the publish ref held before this publish cut, and what it cut.

    A publish running without a claim row (a direct `publish_tree` call, or a
    take that could not be written) records nothing: the row is the lock, and
    this is bookkeeping on it rather than a second record of its own.

    ``leased`` is stored as it comes, None included, because None and ``""`` are
    not the same answer and the detector needs both: ``""`` is the ref genuinely
    absent, which every first publish of a tree finds and which IS comparable,
    and None is a read that failed, which is not. Collapsing None into ``""``
    named every healthy in-flight landing on a tree that had published before,
    and sent a person to kill a live verification.
    """
    claim = session.get(TreePublishClaim, root_id)
    if claim is None or claim.server_pid != os.getpid():
        return
    claim.leased_publish_sha = leased
    claim.cut_sha = cut
    session.add(claim)
    session.commit()


def drop_claim(session: Session, root_id: str) -> None:
    """Forget this process's claim on ``root_id``. Another process's row is left for its boot.

    The in-process record is dropped whatever the database does. A failed
    delete — the session needing a rollback, SQLite's one writer busy — leaves
    the row, and the row names a pid that is still alive; forgetting here is
    what lets the next landing recognise it as stale and steal it instead of
    being refused for the life of the server.
    """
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
