"""A passing canary closes the questions its workspace's failed canaries left open.

A failed canary's tickets are kept so a person can see where it stopped, and so
are the cards its stages raised. A passing canary closes the workspace's
"Nightly canary failed" card (`canary_findings.close_failure_card`) but not
those: blobert's 2026-12-16 canary stopped at verify with a "Decision needed"
card, the cause was fixed, the 12-17 and 12-18 canaries passed, and the card
still asked for a decision on 12-18 until someone ignored it by hand.

So a pass closes every pending card on an earlier failed canary's tickets, as
ignored with a reason (`stale_stage_cards.close_card`), never approved or
rejected: nobody decided the question, a later run made it moot. The failed
canary's tickets themselves are left as they are.
"""

from __future__ import annotations

from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    CanaryStatus,
    WorkspaceCanaryRun,
)
from loregarden.services.canary_purge import canary_tickets
from loregarden.services.stale_stage_cards import announce_closed, close_card
from sqlmodel import Session, col, select


def close_superseded_cards(session: Session, passed: WorkspaceCanaryRun) -> int:
    """Close the pending cards on the tickets of ``passed``'s workspace's failed canaries. Commits."""
    failed = session.exec(
        select(WorkspaceCanaryRun).where(
            WorkspaceCanaryRun.workspace_id == passed.workspace_id,
            # Every failed one is earlier: a canary is not started while one is running.
            WorkspaceCanaryRun.status == CanaryStatus.FAILED,
        )
    ).all()
    ticket_ids = [ticket.id for run in failed for ticket in canary_tickets(session, run)]
    if not ticket_ids:
        return 0
    pending = session.exec(
        select(Approval).where(
            col(Approval.ticket_id).in_(ticket_ids),
            Approval.status == ApprovalStatus.PENDING,
        )
    ).all()
    why = (
        f"Superseded: the canary of {passed.night} passed, so this failed canary's "
        "question needs no answer."
    )
    for card in pending:
        close_card(session, card, why)
    if pending:
        session.commit()
        for card in pending:
            announce_closed(session, card)
    return len(pending)
