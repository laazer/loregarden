"""A stage card answers for its stage only while that stage is still in the
state the card was filed about.

Each stage-bound card is filed because its stage reached one status, and it
stands on that status:

- a park (`stage_parking.park_stage`) moves its stage to AWAITING;
- a rework pause (`rework_pause.file_rework_pause`) is filed on a stage its
  caller has just BLOCKED;
- a block's handover (a HUMAN_ACTION card with a stage key, from
  `block_ticket`) hands over work owed *before* its stage can run, so it stands
  until that stage has run.

Once the stage leaves that status without the card being answered (a requeue,
a fresh dispatch, a pass, a ticket moved on by hand), the card describes a stage
that no longer exists in that shape, and every answer on it acts on the stage
as it is now. 2ce552c3 on lmkr-execution-leaves-11 was a park: requeued once its
contract was fixed, its planner ran and passed, and the card stayed pending with
no safe button.

That rule used to hold for parks alone, and every other card kind leaked the
same way, one inbox cleanup at a time: lg-code-knowledge-1354's verify pause
stayed pending after it was requeued and its implement ran, and
lg-work-model-2945's "commit review.yaml before 'plan' can run" stayed pending
with `plan` done and the ticket three stages on. So the rule is one table,
`STANDS_ON`, keyed by kind, and a new stage-bound kind gets its row there
(`test_every_approval_kind_says_whether_it_stands_on_its_stage` fails until it
does).

A stale card cannot be answered, Ignore closes it without touching the stage,
a dispatch or skip of its stage closes it, a requeue closes it, and the
`STALE_STAGE_CARDS_ARE_CLOSED` invariant closes any that remain.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.workflow_monitor import AUTOFIX_REFUSED_TITLE
from loregarden.services import approval_state
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, col, select

#: `Approval.resolved_by` on a card this module closed, so the inbox history
#: says no person decided it.
SUPERSEDED_BY = "superseded"

#: The stage statuses each stage-bound kind stands on. A pending card of one of
#: these kinds whose stage is in none of its statuses is stale.
STANDS_ON: dict[ApprovalKind, frozenset[StageStatus]] = {
    ApprovalKind.STAGE_PARK: frozenset({StageStatus.AWAITING}),
    ApprovalKind.REWORK_PAUSE: frozenset({StageStatus.BLOCKED}),
    # Work owed before the stage can run: live until the stage has run.
    ApprovalKind.HUMAN_ACTION: frozenset(
        {StageStatus.PENDING, StageStatus.RUNNING, StageStatus.AWAITING, StageStatus.BLOCKED}
    ),
}

#: Kinds that carry a stage key but do not stand on its status, with why. With
#: `STANDS_ON`, every `ApprovalKind` is in exactly one place.
OUTLIVES_ITS_STAGE: dict[ApprovalKind, str] = {
    ApprovalKind.WORKFLOW_GATE: (
        "the gate is what moves its stage on; `UNJUDGED_GATES_CLOSE` owns the stale ones"
    ),
    ApprovalKind.BLOCK_DECISION: (
        "a later stage's gate can wait on it (lg-code-knowledge-1342's ui-design decision "
        "holds its gate); it closes with its ticket or by its answer"
    ),
    ApprovalKind.OPERATOR_QUESTION: (
        "an assumption the gate reviews after its stage passed; it closes with its ticket"
    ),
    ApprovalKind.CLI_PERMISSION: "bound to its run, which answers or abandons it",
    ApprovalKind.CLI_QUESTION: "bound to its run, which answers or abandons it",
}


def stage_status(session: Session, ticket: Ticket, stage_key: str) -> StageStatus | None:
    """``stage_key``'s status on ``ticket``, or None when it has no such stage."""
    instance = workflow_instance_for(session, ticket.id)
    if instance is None:
        return None
    _, stages = resolve_ticket_stages(session, ticket)
    return parse_stage_map(instance, stages).get(stage_key)


def _stands_on(approval: Approval) -> frozenset[StageStatus] | None:
    """The statuses ``approval`` stands on, or None when it is not stage-bound."""
    if not approval.ticket_id or not approval.stage_key:
        return None
    # The monitor's refused autofix is a HUMAN_ACTION with a stage key, but it
    # stands on its finding: the stage it names has usually finished already.
    if approval.title == AUTOFIX_REFUSED_TITLE:
        return None
    return STANDS_ON.get(approval.kind)


def is_stale_stage_card(session: Session, approval: Approval) -> bool:
    """True for a pending stage-bound card whose stage has left what it stands on.

    A card with no ticket, no stage key, or a kind in `OUTLIVES_ITS_STAGE` has
    nothing to be stale against, and is left to its own resolution. A stage the
    ticket no longer has (a template rebind) counts as left.
    """
    stands_on = _stands_on(approval)
    if stands_on is None or approval.status is not ApprovalStatus.PENDING:
        return False
    ticket = session.get(Ticket, approval.ticket_id)
    if ticket is None:
        return False
    return stage_status(session, ticket, approval.stage_key) not in stands_on


def refuse_answering_a_stale_stage_card(session: Session, approval: Approval) -> None:
    """Refuse, before anything is recorded, an approve or reject on a stale card.

    Either answer would move a stage the card no longer describes. Ignore is the
    way to close it, and changes nothing else (`approval_ignore.ignore_effect`).
    """
    if not is_stale_stage_card(session, approval):
        return
    ticket = session.get(Ticket, approval.ticket_id)
    status = stage_status(session, ticket, approval.stage_key) if ticket else None
    now = status.value if status else "gone"
    raise ValueError(
        f"This card is about stage '{approval.stage_key}', which is {now} now, so answering "
        "it would change a stage it no longer describes. Ignore it to close it."
    )


def close_stale_stage_cards(session: Session, ticket: Ticket, stage_key: str, *, why: str) -> int:
    """Close ``ticket``'s pending cards on ``stage_key`` that are stale. Commits.

    Called once the stage has moved (a dispatch sets it RUNNING first), so a
    card raised afterwards by that same dispatch's preflight is untouched: it
    stands on the stage as it is now.
    """
    pending = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            col(Approval.kind).in_(STANDS_ON),
            Approval.status == ApprovalStatus.PENDING,
        )
    ).all()
    stale = [approval for approval in pending if is_stale_stage_card(session, approval)]
    for approval in stale:
        close_card(session, approval, why)
    if stale:
        session.commit()
        for approval in stale:
            announce_closed(session, approval)
    return len(stale)


def close_card(session: Session, approval: Approval, why: str) -> None:
    approval_state.transition(
        approval, ApprovalStatus.IGNORED, caller="stale_stage_cards.close_card"
    )
    approval.resolved_by = SUPERSEDED_BY
    approval.response_json = json.dumps({"ignored_reason": why})
    session.add(approval)


def close_still_pending(
    session: Session,
    approval_ids: Iterable[str],
    why: Callable[[Approval], str | None],
) -> int:
    """Close each card that is still pending and that `why` still has a reason for.

    A repair acts on violations its detector read earlier, so each card is read
    again and judged again: one a person answered in between, or whose reason
    has gone, is left alone. Commits, then announces. Returns how many closed.
    """
    closed: list[Approval] = []
    for approval_id in approval_ids:
        approval = session.get(Approval, approval_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            continue
        reason = why(approval)
        if reason is None:
            continue
        close_card(session, approval, reason)
        closed.append(approval)
    if closed:
        session.commit()
        for approval in closed:
            announce_closed(session, approval)
    return len(closed)


def announce_closed(session: Session, approval: Approval) -> None:
    event_bus.publish(
        session,
        EventType.APPROVAL_RESOLVED,
        workspace_id=approval.workspace_id,
        ticket_id=approval.ticket_id,
        payload={"approval_id": approval.id, "approved": False, "ignored": True},
    )


def close_decided_block_cards(session: Session, ticket: Ticket, stage_key: str, *, why: str) -> int:
    """Close ``ticket``'s pending BLOCK_DECISION cards on ``stage_key``. Commits.

    A decision outlives its stage's status on purpose (`OUTLIVES_ITS_STAGE`), so
    the caller must know something the status does not say: that the block the
    card asks about is gone. `requeue.requeue_stage` knows it — it is the thing
    that cleared it — and calls this only when the ticket it requeued really was
    blocked (lg-carry-product-3304: lg-carry-product-2917 and
    lg-carry-product-898 were requeued at 10:5xZ and their "Decision needed"
    cards stayed in the inbox, asking about a block no longer on either ticket).

    A card on a stage no requeue named is untouched, which is the case the
    exemption was written for: lg-code-knowledge-1342's ui-design decision held
    a later gate while nothing requeued ui-design.
    """
    pending = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).all()
    for approval in pending:
        close_card(session, approval, why)
    if pending:
        session.commit()
        for approval in pending:
            announce_closed(session, approval)
    return len(pending)
