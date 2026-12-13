"""Finding a tree's publish card, apart from the scheduler that files it.

Split out of `tree_publish_scheduler` so `base_delivery` can show the card
holding a landing up without importing the publish path, which moves branches
through `integration_branch_moves`, whose landing guard reads `base_delivery`.
"""

from __future__ import annotations

import threading

from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus, Ticket
from sqlmodel import Session, select

#: Every publish card's title starts with this; the sweep finds them by it.
PUBLISH_CARD_PREFIX = "Publish failed: "

_TIPS_GUARD = threading.Lock()
#: Root id → the tip its publish card was last filed or refreshed for, in this process.
_CARD_TIPS: dict[str, str] = {}


def note_card_tip(root_id: str, tip: str) -> None:
    """Record that ``root``'s publish card now answers for ``tip``; "" forgets it.

    A failure that names no tip (a crash) leaves the tip unknown, so the sweep
    falls back to comparing the tip's commit time with the card's.
    """
    with _TIPS_GUARD:
        if tip:
            _CARD_TIPS[root_id] = tip
        else:
            _CARD_TIPS.pop(root_id, None)


def card_tip(root_id: str) -> str | None:
    """The tip ``root``'s publish card was last filed for here, or None if unknown."""
    with _TIPS_GUARD:
        return _CARD_TIPS.get(root_id)


def is_publish_card(approval: Approval) -> bool:
    """True for a tree's "Publish failed" card, pending or not."""
    return approval.kind is ApprovalKind.HUMAN_ACTION and approval.title.startswith(
        PUBLISH_CARD_PREFIX
    )


def publish_card_title(root: Ticket) -> str:
    return f"{PUBLISH_CARD_PREFIX}{root.external_id or root.id[:8]}"


def pending_publish_cards(session: Session, root: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == publish_card_title(root),
            )
        ).all()
    )


def pending_publish_card(session: Session, root: Ticket) -> Approval | None:
    """The pending publish card on ``root``, if there is one."""
    cards = pending_publish_cards(session, root)
    return cards[0] if cards else None
