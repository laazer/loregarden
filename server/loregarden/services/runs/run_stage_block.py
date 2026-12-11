"""Blocking a stage from a finished run: the recorded reason and the block's settlement.

The two primitives every branch of run completion that blocks a stage goes
through (`run_completion`, `run_provider_recovery`, `run_report_settlement`):
the blocking text, recorded as an artifact, and `settle_block` with the run's
parent orchestration and transitions supplied.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationRun,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.artifact_service import (
    record_blocking_issue,
)
from loregarden.services.block_settlement import BlockSettlement, settle_block
from sqlmodel import Session

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService


def run_blocking_issue(session: Session, ticket: Ticket, run: AgentRun, message: str) -> str:
    return record_blocking_issue(
        session, ticket, run_id=run.id, stage_key=run.stage_key, message=message
    )


def settle_run_block(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    message: str,
    declared: BlockKind | None = None,
    options: list[str] | None = None,
    kind_as_written: str = "",
    repairable: bool = True,
    no_repair_reason: str = "",
) -> BlockSettlement:
    """Classify this block and spend its one repair turn (749 + 750, paired by 802).

    A standalone run has no orchestrator to spend the turn; `settle_block`
    records that as the reason rather than passing over it in silence, as it
    does for a run started with `auto_repair` off."""
    parent = (
        orch.session.get(OrchestrationRun, run.orchestration_run_id)
        if run.orchestration_run_id
        else None
    )
    return settle_block(
        orch.session,
        ticket,
        parent,
        instance=instance,
        stages=stages,
        transitions=orch._resolve_transitions(ticket),
        stage_key=run.stage_key,
        message=message,
        failed_agent=run.agent_id,
        declared=declared,
        options=options,
        kind_as_written=kind_as_written,
        repairable=repairable,
        no_repair_reason=no_repair_reason,
    )
