"""The "Ready to merge" card: its title, and what approving it does.

Apart from `tree_merge_sweep`, which files and closes the card, so
`ApprovalService` can act on one without importing the invariants, which import
their way back to it.
"""

from __future__ import annotations

from loregarden.models.domain import Approval, ApprovalKind, Ticket
from loregarden.services.merge_queue import QueueRefusal
from loregarden.services.merge_queue_github import GitHubReadError
from loregarden.services.merge_queue_requests import admitted_or_refuse, enqueue_ticket
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session

#: Every merge card's title starts with this; the sweep finds them by it.
MERGE_CARD_PREFIX = "Ready to merge: "


def card_title(root: Ticket) -> str:
    return f"{MERGE_CARD_PREFIX}{root.external_id}"


def is_merge_card(approval: Approval) -> bool:
    return approval.kind is ApprovalKind.HUMAN_ACTION and approval.title.startswith(
        MERGE_CARD_PREFIX
    )


def queue_on_approve(session: Session, approval: Approval) -> None:
    """Approving a merge card queues its PR. Raises `ValueError`, with the card
    still pending, when the queue will not take it or GitHub cannot be asked."""
    if not is_merge_card(approval):
        return
    root = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    workspace = workspace_for_ticket(session, root) if root else None
    if root is None or workspace is None:
        raise ValueError("This card's ticket or workspace is gone, so there is nothing to queue.")
    try:
        admitted_or_refuse(enqueue_ticket(session, root, workspace))
    except (QueueRefusal, GitHubReadError) as exc:
        raise ValueError(f"{root.external_id}'s pull request was not queued: {exc}") from exc
