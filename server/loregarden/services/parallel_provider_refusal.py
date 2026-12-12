"""A parallel stage whose lanes the provider refused: onto the next provider, or held.

The single-stage path offers a provider refusal to the workspace's fallback
chain (`run_provider_recovery.settled_by_provider_fallback`). Parallel lanes
never reached it: a lane's run settles with ``advance_workflow=False`` and the
stage is judged here, from every lane at once, so a quota-killed review stage
parked or re-ran on the same provider and nothing was marked. 36 of the 49 Codex
runs refused on 2026-12-05 were review lanes (architecture_reviewer,
gdscript_reviewer, static_qa on blob-mesh-surface-152/153/154).

So the lanes' account refusals (`provider_fallback.ACCOUNT_CAUSES`) go through
the same `plan_switch`: the provider is marked for the workspace, and when the
chain has another provider the stage is re-armed for it.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    BlockOrigin,
    OrchestrationRun,
    ProviderUnavailableCause,
    StageStatus,
    Ticket,
)
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.cli_settings import adapter_for_command, get_ticket_orchestration_runtime
from loregarden.services.exit_action_ledger import stored_run_adapter
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.provider_fallback import Refusal, plan_switch
from loregarden.services.stages.stage_transient_retry import clear_transient_retries
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.usage_limits import UsageLimit
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session

logger = logging.getLogger(__name__)


def lane_refusal(usage_limit: UsageLimit | None, refused_model: str) -> Refusal | None:
    """The account refusal a lane's run carried, or None."""
    if usage_limit is not None:
        reset = usage_limit.reset_at if usage_limit.clears_on_reset else None
        return Refusal(ProviderUnavailableCause.USAGE_LIMIT, reset, usage_limit.quote)
    if refused_model:
        return Refusal(ProviderUnavailableCause.MODEL_UNAVAILABLE, None, refused_model)
    return None


def moved_lanes_to_next_provider(
    session: Session,
    ticket: Ticket,
    stage_key: str,
    refused: list[tuple[str, Refusal]],
) -> bool:
    """Mark each refusing provider and re-arm the stage when the chain has another.

    ``refused`` is (run id, refusal) per lane. Lanes run concurrently on one
    provider, so a provider is planned once however many of its lanes refused.
    """
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        logger.warning(
            "Ticket %s has no workspace; its refused '%s' lanes cannot change provider",
            ticket.external_id,
            stage_key,
        )
        return False
    ticket_adapter = get_ticket_orchestration_runtime(ticket).cli_adapter
    planned: set[str] = set()
    moved_to = ""
    for run_id, refusal in refused:
        run = session.get(AgentRun, run_id)
        if run is None:
            continue
        adapter = stored_run_adapter(run) or adapter_for_command(run.command)
        if not adapter or adapter in planned:
            continue
        planned.add(adapter)
        plan = plan_switch(
            session,
            workspace=workspace,
            ticket_id=ticket.id,
            ticket_adapter=ticket_adapter,
            run=run,
            from_adapter=adapter,
            refusal=refusal,
        )
        if plan is not None and plan.next_adapter:
            moved_to = plan.next_adapter
    if not moved_to:
        return False
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    clear_transient_retries(session, ticket.id, stage_key)
    ticket.blocking_issues = ""
    set_stage_status(ticket, instance, stages, stage_key, StageStatus.PENDING)
    session.add(ticket)
    if instance is not None:
        session.add(instance)
    session.commit()
    logger.warning(
        "Parallel stage %r on ticket %s moves from %s to %s",
        stage_key,
        ticket.external_id,
        ", ".join(sorted(planned)),
        moved_to,
    )
    return True


def block_on_refused_model(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    refused_model: str,
    message: str,
) -> tuple[bool, str]:
    """Block once, for a person: the plan does not include the lanes' model."""
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld(
            "the provider refused the model itself; an agent turn would ask for it again"
        ),
        stage_key=stage_key,
        message=(
            f"'{stage_key}' lanes were refused: {refused_model}. Re-running cannot change "
            "that. Pick a model the plan includes, or add another provider to the "
            "workspace's fallback chain; then clear the provider in Settings → Agent "
            f"runtime and resume the stage. Lanes: {message}"
        ),
        declared=BlockKind.HUMAN_ACTION,
    )
    session.refresh(ticket)
    return False, message


__all__ = ["block_on_refused_model", "lane_refusal", "moved_lanes_to_next_provider"]
