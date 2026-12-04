"""Why a queued entry did not start, recorded once per reason.

The reconcile pass retries every idle lane with work in it every 30 seconds, so a
head that is refused for a standing reason (an external harness drives its ticket,
the ticket holds another lane, the process is draining) is refused again on every
pass. Re-stamping the same reason each time was a write transaction per wedged lane
per pass that told nobody anything new, and on SQLite every write takes the file
lock. So a refusal is written when its reason changes, and `last_failed_at` stays
the moment the entry first met that reason, which is what an invariant's
`entered_at` reads it as.

Kept apart from `queue_lanes` and `queue_dispatch` because both refuse entries,
and `queue_lanes` must not import `queue_dispatch` (see that module's docstring).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.models.domain import (
    AgentSlot,
    OrchestrationDriver,
    OrchestrationRun,
    QueuedRun,
    QueueEntryKind,
    Ticket,
)
from loregarden.services.drain import is_draining, refuse_reason
from loregarden.services.parallel_queue import LIVE_ORCHESTRATION_STATUSES, tickets_holding_lanes
from loregarden.services.reload_hold import RELOAD_HOLD_REASON, holds_starts
from loregarden.services.runnable_readiness import held_sentence, runnable_start_hold
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def record_refusal(session: Session, entry: QueuedRun, reason: str, *, commit: bool = True) -> bool:
    """Write `reason` onto the entry unless it already says exactly that.

    Returns whether anything was written. The entry keeps its status either way;
    only the board's explanation changes.
    """
    if entry.failure_reason == reason:
        return False
    entry.failure_reason = reason
    entry.last_failed_at = datetime.now(timezone.utc)
    session.add(entry)
    if commit:
        session.commit()
    return True


def server_stopping_reason() -> str:
    """Why this process starts nothing now, or "" when it may.

    Shutting down (`drain`), or about to reload onto a landed change (`reload_hold`).
    """
    if is_draining():
        return refuse_reason()
    return RELOAD_HOLD_REASON if holds_starts() else ""


def live_external_orchestration(session: Session, ticket_id: str) -> OrchestrationRun | None:
    """The external-harness orchestration currently driving this ticket, if any."""
    return session.exec(
        select(OrchestrationRun)
        .where(OrchestrationRun.ticket_id == ticket_id)
        .where(OrchestrationRun.driver == OrchestrationDriver.EXTERNAL_MCP)
        .where(col(OrchestrationRun.status).in_(LIVE_ORCHESTRATION_STATUSES))
    ).first()


def external_owner_reason(owner: OrchestrationRun) -> str:
    """The refusal recorded when an external harness is driving the ticket."""
    return (
        f"external orchestration {owner.id} is driving this ticket; "
        "the builtin dispatcher does not race it"
    )


def refused_before_claim(session: Session, head: QueuedRun, slot_number: int) -> bool:
    """Record a refusal that is a read, not a dispatch, and say whether one applied.

    Asked before a lane is claimed, so a head refused for a standing reason costs
    no claim and release. Only for a free lane: behind a busy one the head is
    simply waiting, and nothing should be written about it.
    """
    lane_is_free = session.exec(
        select(AgentSlot.id)
        .where(AgentSlot.slot_number == slot_number)
        .where(AgentSlot.is_available == True)  # noqa: E712
    ).first()
    if lane_is_free is None:
        return False
    if refuse_second_lane(session, head, slot_number):
        return True
    if head.entry_kind is QueueEntryKind.STAGE:
        owner = live_external_orchestration(session, head.ticket_id)
        if owner is not None:
            if record_refusal(session, head, external_owner_reason(owner)):
                logger.warning(
                    "Lane %d stage dispatch skipped for ticket %s: orchestration %s is driving "
                    "it from an external harness",
                    slot_number,
                    head.ticket_id,
                    owner.id,
                )
            return True
        # A STAGE entry IS a single-stage start, which AC1 and the out-of-scope
        # list exempt from the hold by name: `QueueAdmissionService.reserve_stage`
        # is its only writer, and its callers are `work_admission.run_admitted`
        # (the MCP `loregarden_start_stage`) and `api.tickets.start_run` with
        # manual=true. Parking one because the pool was full must not give it a
        # different answer than it would have got on a free lane — nothing
        # retries past a standing refusal, so holding it would make a
        # criteria-less leaf unrepairable by the very stage that adds the
        # criteria.
        return False
    # Last of the standing reasons: an external harness driving the ticket, or a
    # second lane, is a fact about this dispatch, where the hold is a fact about
    # the ticket — and the more specific reason is the useful one on the board.
    # Every remaining kind asks for work DISPATCH, which is what the hold
    # refuses; the entry keeps its place and nothing is claimed.
    return refuse_held_work(session, head)


def refuse_held_work(session: Session, head: QueuedRun) -> bool:
    """Refuse a head whose ticket is not runnable, and say whether one applied.

    A read, so the refusal costs no claim-and-release, and it is recorded through
    `record_refusal` like every other standing reason — the reconcile pass retries
    every idle lane every 30 seconds, and a hold re-stamped per pass would be one
    write per held ticket per tick saying nothing new.
    """
    ticket = session.get(Ticket, head.ticket_id)
    if ticket is None:
        return False
    hold = runnable_start_hold(session, ticket)
    if hold is None:
        return False
    if record_refusal(session, head, held_sentence(hold)):
        logger.warning(
            "Lane dispatch skipped for ticket %s: it is not runnable (%s)",
            head.ticket_id,
            ", ".join(code.value for code in hold.codes),
        )
    return True


def refuse_second_lane(session: Session, head: QueuedRun, slot_number: int) -> bool:
    """645: a ticket holding one lane must not take a second, whichever column
    recorded the first and whichever way this one would be recorded.

    `exclude_slot` keeps a caller that already claimed `slot_number` from
    finding its own claim and refusing itself.
    """
    elsewhere = tickets_holding_lanes(session, exclude_slot=slot_number).get(head.ticket_id)
    if not elsewhere:
        return False
    reason = f"ticket already occupies lane(s) {elsewhere}; one lane per ticket"
    if record_refusal(session, head, reason):
        logger.warning(
            "Lane %d refused for ticket %s: it already holds lane(s) %s",
            slot_number,
            head.ticket_id,
            elsewhere,
        )
    return True
