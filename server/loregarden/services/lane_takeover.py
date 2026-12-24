"""An empty free lane takes work the server queued behind a busy one.

A lane is a serial pipeline, and an entry a person dropped into one waits for it:
that order is theirs ("run this after that"). An entry the server placed is not an
order, only the shortest line at the moment every lane was full. Left there it
waited out whatever that lane was running while another lane stood empty:
lmkr-muse-build-93 sat behind lane 2 on 2026-12-23 with lane 5 free.

`QueuedRun.lane_chosen` tells the two apart. Only entries behind a busy lane are
taken, longest-waiting first; a free lane starts its own.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import AgentSlot, QueuedRun, QueueEntryKind, Ticket
from loregarden.services.parallel_queue import WAITING_STATUSES, tickets_holding_lanes
from loregarden.services.queue_refusals import live_external_orchestration
from loregarden.services.runnable_readiness import runnable_start_hold
from sqlalchemy import update
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _would_start(session: Session, entry: QueuedRun, holding: dict[str, list[int]]) -> bool:
    """Whether no standing reason refuses ``entry``, asked without recording one.

    The same reasons as `queue_refusals.refused_before_claim`, which writes its
    answer on the entry. One still waiting behind a busy lane has met no refusal,
    so moving it only to have it refused would strand it at the head of this lane.
    """
    if entry.ticket_id in holding:
        return False
    if entry.entry_kind is QueueEntryKind.STAGE:
        return live_external_orchestration(session, entry.ticket_id) is None
    ticket = session.get(Ticket, entry.ticket_id)
    return ticket is not None and runnable_start_hold(session, ticket) is None


def take_waiting_entry(session: Session, slot_number: int) -> int | None:
    """Move the longest-waiting movable entry into empty lane ``slot_number``.

    Returns the lane it left, for the caller to renumber, or None when nothing
    moved. The move is conditional on the entry still waiting where it was read:
    two lanes freeing at once must not both take it.
    """
    busy = select(AgentSlot.slot_number).where(AgentSlot.is_available == False)  # noqa: E712
    candidates = session.exec(
        select(QueuedRun)
        .where(col(QueuedRun.status).in_(WAITING_STATUSES))
        .where(QueuedRun.lane_chosen == False)  # noqa: E712
        .where(QueuedRun.slot_number != slot_number)
        .where(col(QueuedRun.slot_number).in_(busy))
        .order_by(col(QueuedRun.created_at), QueuedRun.position)
    ).all()
    if not candidates:
        return None
    holding = tickets_holding_lanes(session)
    for entry in candidates:
        if not _would_start(session, entry, holding):
            continue
        left = entry.slot_number
        moved = session.exec(
            update(QueuedRun)
            .where(col(QueuedRun.id) == entry.id)
            .where(col(QueuedRun.slot_number) == left)
            .where(col(QueuedRun.status).in_(WAITING_STATUSES))
            .values(slot_number=slot_number, position=1)
        )
        session.commit()
        session.refresh(entry)
        if moved.rowcount != 1:
            continue
        logger.info(
            "Lane %d was free and empty; took ticket %s from behind busy lane %d",
            slot_number,
            entry.ticket_id,
            left,
        )
        return left
    return None
