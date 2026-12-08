"""A finished run leaves no approval card waiting for it (lg-intervention-guards-3115).

A CLI permission or question card is answered by the live agent process that
filed it: `permission_bridge` polls for the answer and writes it to the agent's
stdin. Once the run is final, nothing reads that answer. Only a cancel closed
such a card (`run_cancellation`), so a run that failed or timed out left one in
the inbox for good. On lg-work-model-2945 (2026-12-08) four timed-out implement
runs left four, two still pending hours later. `set_run_status` closes them as
the run ends, whatever ended it.
"""

from __future__ import annotations

from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus, RunStatus
from loregarden.models.domain.enums import utcnow
from sqlmodel import Session, col, select

#: Kinds a live agent process polls for an answer (`permission_bridge`).
AGENT_WAITER_KINDS = frozenset({ApprovalKind.CLI_PERMISSION, ApprovalKind.CLI_QUESTION})

#: Statuses after which no process is left to read an answer.
FINAL_RUN_STATUSES = frozenset({RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED})

#: `Approval.resolved_by` on a card its run outlived.
RUN_ENDED = "run_ended"


def waiting_approvals(session: Session, run_id: str) -> list[Approval]:
    """``run_id``'s pending cards that only its own process could answer."""
    return list(
        session.exec(
            select(Approval)
            .where(Approval.run_id == run_id)
            .where(Approval.status == ApprovalStatus.PENDING)
            .where(col(Approval.kind).in_(AGENT_WAITER_KINDS))
        ).all()
    )


def close_waiting_approvals(session: Session, run_id: str, *, resolved_by: str) -> int:
    """Reject ``run_id``'s waiting cards in the caller's transaction; how many it closed.

    `no_autoflush`, so the caller's unflushed edit to the run (the status it is
    setting) is not written ahead of the caller's own commit.
    """
    with session.no_autoflush:
        pending = waiting_approvals(session, run_id)
    now = utcnow()
    for approval in pending:
        approval.status = ApprovalStatus.REJECTED
        approval.resolved_at = now
        approval.resolved_by = resolved_by
        session.add(approval)
    return len(pending)
