"""Human-action cards a tree files on its root ticket, one per title.

The conflict card (`integration_conflict_card`), the waiting-tree card
(`waiting_tree_check`), the missing-UX-answers card (`tree_ux_section`), the
publish card (`publish_cards`) and the merge card (`tree_merge_sweep`) are each keyed by their title on the root: a
finder files the card or refreshes the pending one, and a sweep closes it once
its cause is gone. What each says is its own; how one is found, filed and
closed is the same row written the same way, so it lives here.
"""

from __future__ import annotations

from typing import Any

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus, EventType, Ticket
from loregarden.services import approval_state
from loregarden.services.prepared_action import PreparedAction
from sqlmodel import Session, select


def pending_cards(session: Session, root: Ticket, title: str) -> list[Approval]:
    """The pending human-action cards on ``root`` titled ``title``."""
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == title,
            )
        ).all()
    )


def file_card(
    session: Session,
    root: Ticket,
    *,
    title: str,
    level: str,
    impact: str,
    action: PreparedAction,
) -> Approval:
    """Insert a pending card on ``root`` offering ``action``, committed and refreshed.

    The caller has already looked for a pending card titled ``title`` and
    found none, and logs and announces the card itself: what it says about it
    is its own.
    """
    card = Approval(
        ticket_id=root.id,
        workspace_id=root.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=title,
        level=level,
        impact=impact,
        tool_name=action.command,
        tool_input_json=action.model_dump_json(),
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    return card


def close_cards(
    session: Session,
    root: Ticket,
    title: str,
    *,
    caller: str,
    resolved_by: str,
    payload: dict[str, Any],
) -> list[Approval]:
    """Approve every pending card on ``root`` titled ``title``; returns the cards closed.

    One commit for all of them, then one `APPROVAL_RESOLVED` each carrying
    ``payload`` beside its id, so a client drops the card from the inbox.
    ``caller`` names the writer to `approval_state`, which refuses a card
    someone already answered.
    """
    cards = pending_cards(session, root, title)
    for card in cards:
        approval_state.transition(card, ApprovalStatus.APPROVED, caller=caller)
        card.resolved_by = resolved_by
        session.add(card)
    if not cards:
        return []
    session.commit()
    for card in cards:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=root.workspace_id,
            ticket_id=root.id,
            payload={"approval_id": card.id, **payload},
        )
    return cards
