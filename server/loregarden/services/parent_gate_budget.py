"""How many times the reconcile pass may start a parent's owed gate before a person looks.

`parent_gate_dispatch` restarts a parent's drive whenever its own gate or landing
is owed and nothing is driving it. A drive that ends without touching that stage
or blocking (a stage-budget pause, a hold that clears itself) leaves the parent
exactly where it was, and the next pass would start it again, every pass,
forever. So each dispatch is charged here, and once the budget is spent the
parent is blocked for a person with the reason, never skipped in silence.

The budget is the ticket's transient-retry allowance
(`stage_retry_budget.max_transient_retries`). The charge is a marker of its own,
not a transient-retry row: the requeue each dispatch makes clears those
(`OrchestrationService.refresh_stage_retry_budget`), so they would never add up.
A person's requeue starts a fresh budget: only markers written after the latest
requeue by someone other than the orchestrator count.
"""

from __future__ import annotations

import json
import logging

from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    BlockKind,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.block_settlement import settle_block
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.requeue import requeue_artifact_title
from loregarden.services.stages.stage_retry_budget import resolve_stage_retry_budget
from loregarden.services.tickets.ticket_state_service import InvalidTicketTransition, choose
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The title every dispatch charge carries; the counter finds them by it.
DISPATCH_MARKER_TITLE = "Parent gate dispatch"
#: The actor `parent_gate_dispatch` requeues as; its own requeues reset nothing.
DISPATCH_ACTOR = "orchestrator"

SPENT_REASON = (
    "Its children are resolved and its own '{stage}' is owed, but the {spent} drive(s) the "
    "reconcile pass started for it each ended without running that stage or blocking, so it "
    "is no longer started automatically. Read its last orchestration run for why it stopped, "
    "then requeue '{stage}' (loregarden_requeue_ticket), which starts a fresh budget."
)


def _requeue_actor(record: Artifact) -> str:
    try:
        rows = json.loads(record.content_json or "{}").get("rows", [])
    except json.JSONDecodeError:
        logger.warning(
            "Unreadable requeue record %s on ticket %s; counting it as a person's reset",
            record.id,
            record.ticket_id,
        )
        return ""
    return next((row.get("v", "") for row in rows if row.get("k") == "Actor"), "")


def _last_reset(session: Session, ticket: Ticket) -> Artifact | None:
    """The newest requeue of any stage that someone other than the orchestrator made."""
    records = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.CONTEXT)
        .where(col(Artifact.title).startswith(requeue_artifact_title("")))
        .order_by(col(Artifact.created_at).desc())
    ).all()
    return next((record for record in records if _requeue_actor(record) != DISPATCH_ACTOR), None)


def dispatches_charged(session: Session, ticket: Ticket) -> int:
    """How many drives the reconcile pass has started for this parent since the last reset."""
    query = (
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.CONTEXT)
        .where(Artifact.title == DISPATCH_MARKER_TITLE)
    )
    reset = _last_reset(session, ticket)
    if reset is not None:
        query = query.where(col(Artifact.created_at) > reset.created_at)
    return len(session.exec(query).all())


def dispatch_budget(session: Session, ticket: Ticket) -> int:
    return resolve_stage_retry_budget(session, ticket).max_transient_retries


def charge_dispatch(session: Session, ticket: Ticket, stage_key: str, *, spent: int) -> None:
    """Record one dispatch: the row that authorises it is also the row that explains it."""
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.CONTEXT,
            title=DISPATCH_MARKER_TITLE,
            content_json=json.dumps(
                {
                    "title": DISPATCH_MARKER_TITLE,
                    "rows": [
                        {"k": "Stage", "v": stage_key},
                        {"k": "Dispatch", "v": f"{spent} of {dispatch_budget(session, ticket)}"},
                    ],
                }
            ),
        )
    )
    session.commit()


def block_spent(session: Session, ticket: Ticket, stage_key: str, *, spent: int) -> bool:
    """Block a parent whose dispatch budget is spent, for a person. True when it moved."""
    message = SPENT_REASON.format(stage=stage_key, spent=spent)
    try:
        choose(session, ticket, TicketState.BLOCKED, actor="reconcile", emit=False)
    except InvalidTicketTransition:
        logger.warning(
            "%s spent its owed-gate dispatches but cannot move to blocked from %s; %s",
            ticket.external_id,
            ticket.state,
            message,
            exc_info=True,
        )
        return False
    instance = OrchestrationService(session).get_workflow_instance(ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is not None and stages:
        set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
        session.add(instance)
    ticket.blocking_issues = message
    ticket.next_status = "Blocked"
    session.add(ticket)
    settle_block(
        session,
        ticket,
        stage_key=stage_key,
        message=message,
        instance=instance,
        stages=stages,
        declared=BlockKind.HUMAN_ACTION,
        repairable=False,
        no_repair_reason="no agent turn can tell why a drive stopped without running its stage",
    )
    session.commit()
    logger.warning("%s: %s", ticket.external_id, message)
    return True
