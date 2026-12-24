"""Clear a block and hand the stage back its dispatch budget.

The circuit breaker persists its dispatch markers across orchestration runs
precisely so a stage cannot refresh its own budget by restarting. Only a
deliberate decision clears it — an operator's, through the MCP tool, or a
person's answer to a decision block (749) — and that decision is what this
records: the reason lands on the ticket, so the next reader sees why the
counter was reset rather than finding it mysteriously empty.

A requeue makes a stage ELIGIBLE to run; it does not cause it to run (694).
The caller decides whether to resume the orchestration.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.stale_stage_cards import close_decided_block_cards, close_stale_stage_cards
from loregarden.services.tickets.ticket_stage_control import StageControl
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, col, select, true

logger = logging.getLogger(__name__)


def requeue_artifact_title(stage_key: str) -> str:
    """The title of the record a requeue writes; the reader below finds it by it."""
    return f"Requeued — {stage_key}"


def _latest_requeue(session: Session, ticket_id: str, stage_key: str) -> Artifact | None:
    """The newest requeue record of `stage_key`: the one cutoff every reader compares to."""
    return session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket_id)
        .where(Artifact.kind == ArtifactKind.CONTEXT)
        .where(Artifact.title == requeue_artifact_title(stage_key))
        .order_by(col(Artifact.created_at).desc())
    ).first()


def requeued_since(session: Session, ticket: Ticket, stage_key: str, since: datetime) -> bool:
    """Whether a person requeued `stage_key` after `since`: a decision later than it."""
    record = _latest_requeue(session, ticket.id, stage_key)
    return record is not None and record.created_at > since


def superseded_by_requeue(session: Session, ticket: Ticket, run: AgentRun) -> bool:
    """Whether `run`'s own stage was requeued after it started: its verdict is spent.

    The requeue already put the stage back to PENDING for the run it wants, so
    settling the old run's verdict on top of it undoes a person's decision. On
    blob-sprite-studio-194 (2026-12-08) the operator answered a blocking question
    ten seconds after the agent asked it, the answer requeued `brief`, and the
    asking run's own `blocked` report landed eleven seconds later and re-blocked
    the ticket on the answered question, with nothing left to unblock it. Said
    out loud because the report it drops is the run's claim: it is still
    persisted as the run's stage-report artifact.
    """
    if not requeued_since(session, ticket, run.stage_key, run.created_at):
        return False
    logger.warning(
        "%s: run %s on '%s' finished after a requeue of its stage; its verdict is not "
        "settled and the stage stays PENDING for the run the requeue asked for",
        ticket.external_id,
        run.run_code,
        run.stage_key,
    )
    return True


class SupersededRunClaim(ValueError):
    """A stage claim from the in-flight run a later requeue of that stage replaced.

    A ValueError so both tool boundaries turn it into an ``isError`` result
    carrying the message, with nothing written.
    """


def refuse_superseded_claim(session: Session, ticket: Ticket, stage_key: str) -> None:
    """Refuse `complete_stage` from a run still in flight whose stage was requeued since.

    The tool-path twin of `superseded_by_requeue`: an agent whose question the
    operator answered mid-run can call `complete_stage(blocked)` after the answer
    requeued its stage, which re-blocked the ticket on the answered question
    (blob-sprite-studio-194's sentinel twin). Only an in-flight run is refused: a
    claim made after it finished (an orchestrator settling the requeued stage)
    is the requeue's own follow-through and stands.
    """
    run = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == stage_key)
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    if run is None or run.status not in IN_PROGRESS_RUN_STATUSES:
        return
    if not requeued_since(session, ticket, stage_key, run.created_at):
        return
    raise SupersededRunClaim(
        f"'{stage_key}' was requeued after run {run.run_code} started (an operator answer "
        "or a requeue decided it runs again), so this run's claim no longer settles it and "
        "nothing was written. End your turn; the stage re-runs with the decision in its brief."
    )


def _stage_order(session: Session, ticket: Ticket) -> list[tuple[str, StageStatus]]:
    """The ticket's stages in workflow order with their statuses; [] with no workflow."""
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is None or not stages:
        return []
    return list(parse_stage_map(instance, stages).items())


def _stages_through(session: Session, ticket: Ticket, stage_key: str) -> list[str]:
    """`stage_key` and every stage before it; just `stage_key` off the workflow."""
    keys = [key for key, _ in _stage_order(session, ticket)]
    return keys[: keys.index(stage_key) + 1] if stage_key in keys else [stage_key]


def live_stage_run(
    session: Session, ticket: Ticket, stage_key: str, *, agent_id: str = ""
) -> AgentRun | None:
    """The newest run of `stage_key` (by `agent_id`, when given), unless a requeue
    at or before the stage came after it started.

    A requeue is a person's decision that the stage runs again, so a report
    from a run that started before it is no longer a live claim. Read as one,
    a `blocked` report outlived the requeue that cleared it: the orchestrator's
    pass on blob-sprite-studio-227 (2026-12-04) derived `report:blocked` and
    re-blocked the ticket the operator had just unblocked. A requeue of an
    earlier stage counts too: `requeue_stage` resets the BLOCKED stages after
    it, and each runs again once the requeued one has (`_blocked_after`).
    """
    run = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == stage_key)
        .where(AgentRun.agent_id == agent_id if agent_id else true())
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    if run is None:
        return None
    titles = [requeue_artifact_title(key) for key in _stages_through(session, ticket, stage_key)]
    superseded = session.exec(
        select(Artifact.id)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.CONTEXT)
        .where(col(Artifact.title).in_(titles))
        .where(Artifact.created_at > run.created_at)
        .limit(1)
    ).first()
    return None if superseded is not None else run


def pending_requeue_reason(session: Session, ticket: Ticket, stage_key: str, run: AgentRun) -> str:
    """The reason a person requeued `stage_key`, for the first run after it; else "".

    A requeue clears `blocking_issues`, the brief's fallback, so without this
    the run it dispatches read nothing of why. lg-milestone-that-1424 was
    requeued on 2026-11-27 naming the one jest test its landing failed, and its
    implementer reported a zero diff, never told. Only the first run after the
    requeue reads it: a later run of the stage was dispatched for its own
    reason, which the requeue does not describe.
    """
    record = _latest_requeue(session, ticket.id, stage_key)
    if record is None:
        return ""
    later_run = session.exec(
        select(AgentRun.id)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == stage_key)
        .where(AgentRun.id != run.id)
        .where(AgentRun.created_at > record.created_at)
        .limit(1)
    ).first()
    if later_run is not None:
        return ""
    try:
        rows = json.loads(record.content_json or "{}").get("rows", [])
    except json.JSONDecodeError:
        logger.warning(
            "Unparseable requeue record %s on %s; its reason is not shown to the agent",
            record.id,
            ticket.external_id,
            exc_info=True,
        )
        return ""
    return next((row["v"] for row in rows if row.get("k") == "Reason"), "")


def _blocked_after(session: Session, ticket: Ticket, stage_key: str) -> list[str]:
    """The BLOCKED stages that come after ``stage_key`` in the ticket's workflow.

    Each runs again once ``stage_key`` has, so its block no longer describes
    anything. Left BLOCKED, it held the ticket: requeuing `implement` on a
    ticket blocked at `done` made `implement` pending and the ticket still not
    clear to run (lg-milestone-that-1423). A BLOCKED stage *before* it is a
    separate block and is left for `requeue_outcome` to report.
    """
    order = _stage_order(session, ticket)
    keys = [key for key, _ in order]
    if stage_key not in keys:
        return []
    return [
        key for key, status in order[keys.index(stage_key) + 1 :] if status is StageStatus.BLOCKED
    ]


def requeue_stage(
    session: Session,
    orch: StageControl,
    ticket: Ticket,
    *,
    stage_key: str,
    reason: str,
    actor: str,
    state: TicketState = TicketState.BACKLOG,
) -> None:
    """Put `stage_key` back to PENDING with a fresh budget and no block."""
    if not reason.strip():
        raise ValueError("A reason is required — it is the record of why the block was cleared.")
    if not stage_key:
        raise ValueError("This ticket is not on a workflow stage — nothing to requeue.")

    # Read before the clear below: the decision card this requeue supersedes is
    # identified by the block having been there, not by the stage's status.
    was_blocked = bool(ticket.blocking_issues.strip()) or ticket.block_kind is not None

    unblocked = _blocked_after(session, ticket, stage_key)
    for later in unblocked:
        orch.update_ticket_manual(
            ticket, UpdateTicketRequest(stage_key=later, stage_status=StageStatus.PENDING)
        )
    orch.update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            stage_key=stage_key,
            stage_status=StageStatus.PENDING,
            state=state,
            auto_state=True,
        ),
    )
    if ticket.workflow_stage_key != stage_key:
        orch.update_ticket_manual(
            ticket,
            UpdateTicketRequest(
                workflow_stage_key=stage_key,
                workflow_stage_status=StageStatus.PENDING,
            ),
        )
    orch.refresh_stage_retry_budget(ticket, stage_key)
    ticket.blocking_issues = ""
    ticket.next_status = ""
    ticket.revision += 1
    ticket.last_updated_by = actor
    ticket.block_kind = None
    session.add(ticket)
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.CONTEXT,
            title=requeue_artifact_title(stage_key),
            content_json=json.dumps(
                {
                    "title": requeue_artifact_title(stage_key),
                    "rows": [
                        {"k": "Stage", "v": stage_key},
                        {"k": "Reason", "v": reason},
                        {"k": "Actor", "v": actor},
                    ],
                }
            ),
        )
    )
    # The artifact is the durable record; the decision is what puts the reason
    # on the history rail, beside the block it cleared.
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.REQUEUED,
        stage_key=stage_key,
        reason=reason,
        evidence={"actor": actor},
    )
    session.commit()
    # The block is cleared, so a pause on this stage asks a question the
    # requeue just answered (lg-code-knowledge-1354's verify pause outlived its
    # requeue by hours). A stage after it that was unblocked loses its pause too.
    for key in (stage_key, *unblocked):
        close_stale_stage_cards(session, ticket, key, why=f"Closed when '{key}' was requeued")
    # A decision card asks whether to clear this block; the requeue is that
    # answer, so the card should say it was taken rather than stay pending
    # (lg-carry-product-3304).
    if was_blocked:
        close_decided_block_cards(
            session,
            ticket,
            stage_key,
            why=f"Closed when '{stage_key}' was requeued: {reason}",
        )
