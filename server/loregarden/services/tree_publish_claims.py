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

The algorithm itself now lives in `services.process_claims`, which this module
is an adapter over: the LANDING asks the same question of `ticket.id` one step
above the publish (lg-carry-product-3534), and the same algorithm keyed on a
different id is one algorithm. Everything this module exported still has the
same signature and renders the same text; the module-level `_remember_held`,
`_ours`, `_holder_or_steal`, `_taking` and `pid_alive` below are the seams the
race tests hold a take open at, and the registry resolves them through this
module at call time so those patches still bite.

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
from collections.abc import Iterator
from contextlib import contextmanager

from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain import TreePublishClaim
from loregarden.services.process_claims import (
    HOLDER_UNKNOWN,
    ClaimHeld,
    ClaimSeams,
    ClaimTable,
    ClaimWording,
    ProcessClaims,
    TakeVerdict,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

__all__ = [
    "HOLDER_UNKNOWN",
    "ClaimHeld",
    "all_claims",
    "claims_here",
    "drop_claim",
    "held_here",
    # Re-exported deliberately: the interleaved-steal tests patch `pid_alive`
    # HERE to hold one landing between its read and its delete, and the registry
    # resolves it through this module so that patch reaches the moved code.
    "pid_alive",
    "record_cut",
    "write_claim",
]

#: The publish's own words. `consequence` and `unknown_consequence` are the text
#: a reader has seen since 2026-12-17 and are byte-for-byte what they were: one
#: registry renders both refusals, so a shared clause would reword this one into
#: the landing's ("queued for nothing and started no tests" for a step that cuts
#: a commit).
_WORDING = ClaimWording(
    what="publish of this tree",
    consequence="this landing cut nothing",
    unknown_consequence="This landing cut nothing; the next landing on this tree publishes",
    kind="publish",
    subject="tree",
    verb="publish",
    no_holder_tail="The next landing on this tree publishes",
)

_COLUMNS = ClaimTable(
    table=TreePublishClaim,
    key_col=col(TreePublishClaim.root_id),
    pid_col=col(TreePublishClaim.server_pid),
    started_col=col(TreePublishClaim.started_at),
    key_of=lambda row: row.root_id,
    pid_of=lambda row: row.server_pid,
    started_of=lambda row: row.started_at,
    new_row=lambda key, **fields: TreePublishClaim(root_id=key, **fields),
)

#: Resolved through this module's own names at call time, which is what keeps
#: the race tests' patches biting after the move.
_SEAMS = ClaimSeams(
    remember_held=lambda root_id: _remember_held(root_id),
    ours=lambda root_id: _ours(root_id),
    pid_alive=lambda pid: pid_alive(pid),
    holder_or_steal=lambda session, root_id: _holder_or_steal(session, root_id),
)

_CLAIMS = ProcessClaims(_COLUMNS, wording=_WORDING, seams=_SEAMS)


def _remember_held(root_id: str) -> None:
    """Record that the landing running here is the one publishing ``root_id``."""
    _CLAIMS.remember_held(root_id)


def _forget_held(root_id: str) -> None:
    """Forget ``root_id``, but only if the landing running here is the one holding it."""
    _CLAIMS.forget_held(root_id)


def held_here(root_id: str) -> bool:
    """Whether a publish of ``root_id`` is running in THIS process, holding the claim."""
    return _CLAIMS.held_here(root_id)


def _held_by_this_landing(root_id: str) -> bool:
    """Whether the claim on ``root_id`` was taken by the landing running here."""
    return _CLAIMS.held_by_this_actor(root_id)


def _ours(root_id: str) -> bool:
    """Whether this process is taking ``root_id``'s claim or already publishing it."""
    return _CLAIMS.ours(root_id)


@contextmanager
def _taking(root_id: str) -> Iterator[None]:
    """Say this process is taking ``root_id`` for as long as the take runs."""
    with _CLAIMS.taking(root_id):
        yield


def _steal_the_row_that_was_read(session: Session, existing: TreePublishClaim) -> bool:
    """Delete ``existing`` itself, never whatever row now holds its key."""
    return _CLAIMS.steal_the_row_that_was_read(session, existing)


def _holder_or_steal(session: Session, root_id: str) -> ClaimHeld | TakeVerdict | None:
    """Who holds ``root_id``'s publish, None once the row is gone or stolen."""
    return _CLAIMS.holder_or_steal(session, root_id)


def _insert_claim(session: Session, root_id: str, workspace_id: str) -> bool:
    """Write this process's claim. False when another writer got there first."""
    return _CLAIMS.insert_claim(
        session, root_id, {"workspace_id": workspace_id, "server_pid": os.getpid()}
    )


def write_claim(session: Session, root_id: str, workspace_id: str) -> ClaimHeld | None:
    """Take the publish lock on ``root_id`` for this process. None when it is taken.

    Answers `ClaimHeld` when another live process holds it, having written
    nothing — the refusal's whole value is saying how long the holder has held
    it, and a take that stamps the row before refusing reports zero seconds
    every time.
    """
    return _CLAIMS.write_claim(session, root_id, workspace_id=workspace_id, server_pid=os.getpid())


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
    """
    _CLAIMS.drop_claim(session, root_id)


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


def reset_process_state() -> None:
    """Drop this registry's in-process record. For test helpers only."""
    _CLAIMS.reset_process_state()
