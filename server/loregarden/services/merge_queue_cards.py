"""The inbox card a stopped merge-queue entry files, found and closed by its PR.

Kept apart from `merge_queue_reports` (which files the card and needs the
ticket service) so `merge_queue` itself can close a card when a PR is queued
again without importing its way back into itself.
"""

from __future__ import annotations

from collections.abc import Sequence

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    MergeQueueEntry,
    MergeQueueState,
)
from loregarden.services import approval_state
from sqlmodel import Session, col, select

#: Every queue card's title starts with this.
QUEUE_CARD_PREFIX = "Merge queue stopped: "
RESOLVED_BY_QUEUE = "merge_queue"


def queue_card_title(entry: MergeQueueEntry) -> str:
    return f"{QUEUE_CARD_PREFIX}PR #{entry.pr_number}"


def is_queue_card(approval: Approval) -> bool:
    """Whether ``approval`` is a stopped entry's card.

    Ignore is its one answer: no handler acts on Approve or Reject of it, and
    the retry it names is a command the card shows, not a button.
    """
    return approval.kind == ApprovalKind.HUMAN_ACTION and approval.title.startswith(
        QUEUE_CARD_PREFIX
    )


def _card_pr(approval: Approval) -> int | None:
    """The PR number a queue card's title names, or None for any other card."""
    if not is_queue_card(approval):
        return None
    number = approval.title.removeprefix(f"{QUEUE_CARD_PREFIX}PR #")
    return int(number) if number.isdigit() else None


def merged_since_stopped(session: Session, approvals: Sequence[Approval]) -> set[str]:
    """Ids of the queue cards whose PR later merged through the queue.

    Read from the queue's own entries: an entry for the same PR, in the same
    workspace, that reached MERGED after the card was filed. A PR merged
    outside the queue records no entry here, so it reads as not merged.
    """
    cards = [(card, pr) for card in approvals if (pr := _card_pr(card)) is not None]
    if not cards:
        return set()
    merged = session.exec(
        select(MergeQueueEntry)
        .where(MergeQueueEntry.state == MergeQueueState.MERGED)
        .where(col(MergeQueueEntry.pr_number).in_({pr for _, pr in cards}))
        .where(col(MergeQueueEntry.workspace_id).in_({card.workspace_id for card, _ in cards}))
    ).all()
    landed: dict[tuple[str, int], list[MergeQueueEntry]] = {}
    for entry in merged:
        landed.setdefault((entry.workspace_id, entry.pr_number), []).append(entry)
    return {
        card.id
        for card, pr in cards
        if any(
            entry.state_changed_at >= card.created_at
            for entry in landed.get((card.workspace_id, pr), [])
        )
    }


def pending_cards(session: Session, entry: MergeQueueEntry) -> list[Approval]:
    """The open stopped cards for ``entry``'s pull request."""
    return list(
        session.exec(
            select(Approval).where(
                # By workspace, not ticket: a PR admitted by number has none,
                # and `ticket_id == NULL` matches no row. The title names the PR.
                Approval.workspace_id == entry.workspace_id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == queue_card_title(entry),
            )
        ).all()
    )


def close_card(session: Session, entry: MergeQueueEntry, *, reason: str) -> int:
    cards = pending_cards(session, entry)
    for card in cards:
        approval_state.transition(
            card, ApprovalStatus.APPROVED, caller="merge_queue_cards.close_card"
        )
        card.resolved_by = RESOLVED_BY_QUEUE
        session.add(card)
    if not cards:
        return 0
    session.commit()
    for card in cards:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=entry.workspace_id,
            ticket_id=entry.ticket_id,
            payload={"approval_id": card.id, "reason": reason},
        )
    return len(cards)
