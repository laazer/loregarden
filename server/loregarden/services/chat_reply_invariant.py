"""Invariant: no Home chat reply stays pending after its run ended (lg-carry-product-3282).

A pending reply is what the composer's busy state and Drive's hold both read as
"a turn is running". Its run can end without it: the lease sweep or a boot
reaper fails the run, and the reply's own settle lived on a thread that is gone.
The thread then reads as busy forever, and a driven initiative's thread is held
from waking. Boot settles these (`fail_interrupted_baxter_chat_turns`); this
settles one that arises between boots.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import AgentRun, BaxterChatMessage, InvariantReentry
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select

#: How long after its run ended a reply may still be pending. A turn ends its
#: run first and settles its reply just after, in the same thread, so a reply
#: pending this long after is one nothing will settle.
REPLY_SETTLE_GRACE = timedelta(minutes=5)

#: What the settled reply says.
ORPHANED_REPLY_MESSAGE = (
    "This turn's run ended without finishing its reply. Send the message again."
)


def _orphaned(session: Session) -> list[tuple[BaxterChatMessage, AgentRun]]:
    cutoff = utcnow() - REPLY_SETTLE_GRACE
    rows = session.exec(
        select(BaxterChatMessage, AgentRun)
        .join(AgentRun, col(AgentRun.id) == col(BaxterChatMessage.run_id))
        .where(
            BaxterChatMessage.status == "pending",
            col(AgentRun.status).in_(TERMINAL_RUN_STATUSES),
        )
    ).all()
    return [
        (reply, run)
        for reply, run in rows
        if run.finished_at is not None and as_utc(run.finished_at) <= cutoff
    ]


def _pending_after_their_run(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=reply.id,
            ticket_id=None,
            entered_at=run.finished_at,
            detail=(
                f"chat reply {reply.id} on thread {reply.session_id} is pending, but its run "
                f"{run.run_code} ended {run.status.value}"
            ),
        )
        for reply, run in _orphaned(session)
    ]


def _settle_orphaned_replies(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    settled = 0
    for reply, _run in _orphaned(session):
        if reply.id not in wanted:
            continue
        reply.content = ORPHANED_REPLY_MESSAGE
        reply.status = "failed"
        session.add(reply)
        settled += 1
    if settled:
        session.commit()
    return settled


CHAT_REPLIES_SETTLE_WITH_THEIR_RUN = Invariant(
    name="chat_replies_settle_with_their_run",
    ticket="lg-carry-product-3282",
    statement="no Home chat reply stays pending more than five minutes after its run ended",
    detect=_pending_after_their_run,
    repair=_settle_orphaned_replies,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 13),
    expected_because=(
        "a run can be ended by the lease sweep or a reaper while its turn's thread, which "
        "settles the reply, is gone"
    ),
)
