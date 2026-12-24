"""Blocking a stage from a finished run: the recorded reason and the block's settlement.

The primitives every branch of run completion that blocks a stage goes
through (`run_completion`, `run_provider_recovery`, `run_report_settlement`):
`block_run_stage` records the blocking text as an artifact and marks the stage
(and, when asked, the ticket) blocked; `settle_run_block` then runs
`settle_block` with the run's parent orchestration and transitions supplied.
Thirteen branches wrote the first three steps out by hand; what each does
between them and the settlement (a wait record, a log line) stays its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationRun,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.artifact_service import (
    record_blocking_issue,
)
from loregarden.services.block_settlement import BlockSettlement, settle_block
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService


def run_blocking_issue(session: Session, ticket: Ticket, run: AgentRun, message: str) -> str:
    return record_blocking_issue(
        session, ticket, run_id=run.id, stage_key=run.stage_key, message=message
    )


def block_run_stage(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    message: str,
    *,
    halt_ticket: bool,
) -> None:
    """Record ``message`` as the ticket's blocking issue and mark ``run``'s stage blocked.

    ``halt_ticket`` also moves the ticket itself to BLOCKED (unemitted: the
    caller's settlement publishes). The caller settles the block after this,
    with `settle_run_block`.
    """
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    if halt_ticket:
        choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)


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
