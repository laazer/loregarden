"""Refuse a stage dispatch whose provider is out until a known time, before it spawns.

`provider_unavailability` records a provider refusing work in a workspace, and
the fallback chain routes around a marked provider. When nothing is left to
route to (no chain, every entry out, or a pinned provider), the dispatch used to
spawn anyway: on 2026-12-05 four review stages of blob-mesh-surface-152/153/154
each ran Codex twelve times in ten minutes into the same usage limit.

A mark with a reset time is a fact with an end: every run before then meets the
same refusal. So the stage is not started; it is parked behind the same
`USAGE_LIMIT_WAIT` marker a usage-limited run leaves (`usage_limit_wait`), and
the reconcile pass resumes it once the reset passes, when the mark has lapsed.

A mark with no reset is left to the run: a person fixing a sign-in or a plan
resumes the stage and expects it to run, and a run that meets the refusal again
blocks once and re-marks. That costs at most one run per person's action.
"""

from __future__ import annotations

import logging
from datetime import timezone

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.cli_settings import get_ticket_orchestration_runtime
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.provider_fallback import held_message, resolve_dispatch_choice
from loregarden.services.provider_unavailability import live_unavailability
from loregarden.services.runs.run_stage_block import run_blocking_issue, settle_run_block
from loregarden.services.stages.stage_retry_budget import refund_stage_dispatch_budget
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.usage_limit_wait import record_usage_limit_wait
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session

logger = logging.getLogger(__name__)


def held_for_unavailable_provider(
    session: Session,
    orchestration: OrchestrationService,
    run: AgentRun,
    ticket: Ticket,
    workspace: Workspace,
) -> AgentRun | None:
    """Park the stage and cancel ``run`` when its provider is out until a known time.

    Returns the cancelled run, or None when the provider this run would spawn on
    has no live mark with a reset.
    """
    choice = resolve_dispatch_choice(
        session,
        workspace=workspace,
        ticket_adapter=get_ticket_orchestration_runtime(ticket).cli_adapter,
        agent_id=run.agent_id,
        ticket_id=ticket.id,
        stage_key=run.stage_key,
    )
    mark = live_unavailability(session, workspace.id).get(choice.adapter)
    if mark is None or mark.reset_at is None:
        return None
    reset = mark.reset_at.replace(tzinfo=timezone.utc)
    message = held_message(choice.adapter, mark.cause, reset, run.stage_key)
    cancelled = orchestration.complete_run(
        run, status=RunStatus.CANCELLED, stderr=message, advance_workflow=False
    )
    instance, stages = orchestration._resolve_stages(ticket)
    ticket.blocking_issues = run_blocking_issue(session, ticket, run, message)
    if instance and stages:
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        session.add(instance)
    choose(session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    record_usage_limit_wait(session, ticket.id, run.stage_key, run_id=run.id, reset_at=reset)
    # Not an attempt at the work: nothing spawned, so the dispatch is handed back.
    refund_stage_dispatch_budget(session, ticket.id, run.stage_key)
    session.add(ticket)
    session.commit()
    if instance and stages:
        settle_run_block(
            orchestration,
            ticket,
            run,
            instance,
            stages,
            message=message,
            declared=BlockKind.HARNESS,
            repairable=False,
            no_repair_reason=(
                f"'{run.stage_key}' was not started because its provider is out until a "
                "known time; it resumes automatically then, so no repair turn and no "
                "person is needed."
            ),
        )
    logger.warning(
        "Stage %r on ticket %s not started: %s is %s until %s",
        run.stage_key,
        ticket.external_id,
        choice.adapter,
        mark.cause.value,
        reset.isoformat(),
    )
    return cancelled


__all__ = ["held_for_unavailable_provider"]
