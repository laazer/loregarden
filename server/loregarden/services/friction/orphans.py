"""A friction loop exists only as the filings that name it.

`record_friction` writes a loop and its first evidence row in one commit, so a
filing never leaves a loop bare. Deleting a ticket does: `friction_evidence`
names its ticket and goes with it, while `friction_loops` names no ticket and
stays. The nightly canary purge did exactly that on 2026-12-16, leaving two
loops filed from `lor-nightly-canary-2-223` with nothing behind them, and
their stored role, exit and `first_seen_at` would have outranked the next real
filing of the same loop (`record.py` keeps the loop's first answers).

So whoever deletes evidence drops the loops it emptied, in the same
transaction (`drop_loops_without_evidence`), and the invariant catches a
deleter that forgot.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.services.invariants import Invariant, Violation
from sqlalchemy import delete, exists, select
from sqlmodel import Session, col

logger = logging.getLogger(__name__)


def _has_no_evidence():
    return ~exists().where(col(FrictionEvidence.loop_id) == col(FrictionLoop.id))


def drop_loops_without_evidence(session: Session, loop_ids: Iterable[str]) -> int:
    """Delete those of ``loop_ids`` no evidence row names any more. Does not commit."""
    ids = list(set(loop_ids))
    if not ids:
        return 0
    result = session.connection().execute(
        delete(FrictionLoop).where(col(FrictionLoop.id).in_(ids)).where(_has_no_evidence())
    )
    return result.rowcount or 0


def _detect(session: Session) -> list[Violation]:
    rows = session.connection().execute(
        select(col(FrictionLoop.id), col(FrictionLoop.loop)).where(_has_no_evidence())
    )
    return [
        Violation(
            subject_id=loop_id,
            ticket_id=None,
            # Nothing records when the evidence went, so it cannot pass for backlog.
            entered_at=None,
            detail=f"friction loop {loop_id} has no evidence row left: {loop[:120]}",
        )
        for loop_id, loop in rows
    ]


def _repair(session: Session, violations: Sequence[Violation]) -> int:
    dropped = drop_loops_without_evidence(session, (v.subject_id for v in violations))
    session.commit()
    if dropped:
        logger.warning("friction: dropped %d loop(s) whose evidence was deleted", dropped)
    return dropped


FRICTION_LOOPS_KEEP_THEIR_EVIDENCE = Invariant(
    name="friction_loops_keep_their_evidence",
    ticket="lg-carry-product-828",
    statement="every friction loop is named by at least one friction evidence row",
    detect=_detect,
    repair=_repair,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 17),
    prevented_by=(
        "server/tests/test_canary_purge.py::"
        "test_purging_a_canary_drops_the_friction_loops_only_it_filed"
    ),
)
