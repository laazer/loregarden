"""Put a new card in the inbox: insert it, commit, and tell the live clients.

Block decisions, operator questions, rework pauses and exit-action gates each
added their card, committed, and published `APPROVAL_REQUESTED` in the same
words. The event is what makes the card appear without a reload, so a writer
that forgot it would leave a pending card nobody sees until they refresh.
"""

from __future__ import annotations

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import Approval, EventType
from sqlmodel import Session


def raise_card(session: Session, approval: Approval, *, stage_key: str | None = None) -> Approval:
    """Insert and commit `approval`, then publish it to the inbox. Returns it, refreshed.

    `stage_key` goes in the event's payload for the cards whose clients group
    by stage; a card that names none publishes only its id.
    """
    session.add(approval)
    session.commit()
    session.refresh(approval)
    payload: dict[str, object] = {"approval_id": approval.id}
    if stage_key is not None:
        payload["stage_key"] = stage_key
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=approval.workspace_id,
        ticket_id=approval.ticket_id,
        payload=payload,
    )
    return approval
