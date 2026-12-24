"""Ignoring an approval: what it does to whatever is waiting, decided in one place.

An inbox card can outlive its reason. The ticket finished, a second card says
the same thing, it was filed by a test. Approve and Reject both assert a
decision about the work, which is wrong for a card nobody needs to decide.
Ignore closes it with a reason instead (`ApprovalStatus.IGNORED`).

Closing a card must not strand what is waiting on it. A run blocked on a
permission prompt would poll until its timeout, and a parked stage would sit
with no card left to say why. So ignoring answers a live waiter the way Reject
would, and `ignore_effect` says beforehand which waiter that is, so the inbox
can warn before the click.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    ADVISORY_APPROVAL_KINDS,
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    IgnoreEffect,
    Ticket,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES, IN_PROGRESS_RUN_STATUSES
from loregarden.services import approval_state
from loregarden.services.runs.run_approvals import AGENT_WAITER_KINDS
from loregarden.services.stale_stage_cards import is_stale_stage_card
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session

#: Kinds a ticket's stage is parked on until someone answers.
_STAGE_WAITER_KINDS = frozenset(
    {
        ApprovalKind.WORKFLOW_GATE,
        ApprovalKind.REWORK_PAUSE,
        ApprovalKind.STAGE_PARK,
        ApprovalKind.BLOCK_DECISION,
    }
)

logger = logging.getLogger(__name__)

#: The longest reason kept. A reason is a sentence, not a report.
MAX_IGNORE_REASON = 500


class ClosedReason(BaseModel):
    """What a closed card's `response_json` holds, as far as the grounds go.

    One declaration for a column four writers share (this module,
    `stale_stage_cards.close_card`, `closed_workflow_guard`, the
    reference-survey inbox) and nothing validates. `extra="ignore"` so a row
    carrying a relay or an answer beside the reason still parses.
    """

    model_config = ConfigDict(extra="ignore")

    ignored_reason: str = ""


def ignored_reason(approval: Approval) -> str:
    """Why a card was closed, or "" when nothing readable says.

    The rows go back to before any writer wrote a reason, and the column takes
    every shape JSON can: unset, `{}`, the key empty or null, a body that is not
    JSON, JSON that is not an object, a reason that is not a string. Every one
    of those is "no reason", not an error — a raise here would be the approval
    history's error state for every ticket carrying one such row, not just that
    row.
    """
    try:
        return ClosedReason.model_validate_json(approval.response_json or "{}").ignored_reason
    except ValidationError:
        # silent-ok: a reason is optional on this column by design; "no readable
        # reason" is the answer the caller renders, and it is not a failure.
        return ""


def ignore_effect(session: Session, approval: Approval) -> IgnoreEffect:
    """What ignoring ``approval`` now would do to whatever waits on it."""
    if approval.kind in AGENT_WAITER_KINDS:
        run = session.get(AgentRun, approval.run_id) if approval.run_id else None
        if run is not None and run.status in IN_PROGRESS_RUN_STATUSES:
            return IgnoreEffect.DENIES_AGENT
        return IgnoreEffect.NONE
    if is_stale_stage_card(session, approval):
        # Its stage has moved on; declining it would block a stage it no longer describes.
        return IgnoreEffect.NONE
    if approval.kind in _STAGE_WAITER_KINDS and approval.ticket_id:
        ticket = session.get(Ticket, approval.ticket_id)
        if ticket is not None and ticket.state not in CLOSED_TICKET_STATES:
            return IgnoreEffect.DECLINES_STAGE
    return IgnoreEffect.NONE


def validated_ignore_reason(reason: str) -> str:
    """The reason as stored. Raises ``ValueError`` for an empty or oversized one:
    an ignored card with no reason is a dismissal nobody can audit."""
    cleaned = reason.strip()
    if not cleaned:
        raise ValueError("Ignoring an approval needs a reason")
    if len(cleaned) > MAX_IGNORE_REASON:
        raise ValueError(f"Ignore reason is over {MAX_IGNORE_REASON} characters")
    return cleaned


def ignore_approval(
    session: Session,
    approval_id: str,
    *,
    reason: str,
    decline_stage: Callable[[Ticket, Approval, str], None],
) -> Approval:
    """Mark ``approval`` ignored with ``reason`` and answer whatever waits on it.

    A parked stage is answered through ``decline_stage``, the same ticket
    resolution Reject runs; a blocked agent's poller reads `IGNORED` as a
    denial (`denial_message`). Raises ``ValueError`` for a missing reason, a
    missing approval, or one already resolved.
    """
    cleaned = validated_ignore_reason(reason)
    approval = session.get(Approval, approval_id)
    if not approval:
        raise ValueError("Approval not found")
    if approval.status != ApprovalStatus.PENDING:
        raise ValueError("Approval already resolved")
    effect = ignore_effect(session, approval)

    approval_state.transition(approval, ApprovalStatus.IGNORED, caller="ignore_approval")
    approval.response_json = ClosedReason(ignored_reason=cleaned).model_dump_json()
    session.add(approval)
    session.commit()

    # An advisory question parks no stage, but the gate may be holding for it,
    # and its ticket resolution is what releases that hold.
    if effect is IgnoreEffect.DECLINES_STAGE or approval.kind in ADVISORY_APPROVAL_KINDS:
        ticket = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
        if ticket:
            decline_stage(ticket, approval, f"Ignored in the inbox: {cleaned}")
    logger.info("Approval %s ignored (%s): %s", approval.id, effect.value, cleaned)
    event_bus.publish(
        session,
        EventType.APPROVAL_RESOLVED,
        workspace_id=approval.workspace_id,
        ticket_id=approval.ticket_id,
        payload={"approval_id": approval.id, "approved": False, "ignored": True},
    )
    return approval


def denial_message(approval: Approval) -> str:
    """What a waiting agent is told when its prompt was rejected or ignored."""
    if approval.status is ApprovalStatus.IGNORED:
        reason = ignored_reason(approval)
        return (
            f"Ignored in Loregarden approval inbox: {reason}"
            if reason
            else ("Ignored in Loregarden approval inbox")
        )
    return "Rejected in Loregarden approval inbox"
