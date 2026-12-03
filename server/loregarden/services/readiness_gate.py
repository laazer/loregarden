"""The drivers' half of `stage_readiness`: block a ticket whose next stage lacks an input.

Apart from `stage_readiness` because blocking goes through
`orchestration_callbacks`, which imports `orchestration`, and `orchestration`
imports `stage_readiness` for the check at `start_run`.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    BlockOrigin,
    OrchestrationRun,
    StageStatus,
    Ticket,
    WorkflowStageDef,
)
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.missing_input_decision import options_for_missing
from loregarden.services.operator_questions import gate_hold_detail, is_gate_stage
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.stage_readiness import (
    block_line,
    missing_inputs,
    record_inputs_missing,
)
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import next_executable_stage, parse_stage_map
from sqlmodel import Session


@dataclass(frozen=True)
class _NextStage:
    stage: WorkflowStageDef
    stages: list[WorkflowStageDef]
    statuses: dict[str, StageStatus]


def _next_stage(session: Session, ticket: Ticket) -> _NextStage | None:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is None or not stages:
        return None
    statuses = parse_stage_map(instance, stages)
    target_key = next_executable_stage(stages, statuses)
    target = next((stage for stage in stages if stage.key == target_key), None)
    return None if target is None else _NextStage(target, stages, statuses)


def block_if_unready(session: Session, orch_run: OrchestrationRun, ticket: Ticket) -> bool:
    """What both drivers do before choosing a stage. True when the ticket blocked.

    A missing diff is asked as a decision whose answers the control plane carries
    out (`missing_input_decision`): requeueing the stage that found nothing would
    only be refused again.
    """
    found = _next_stage(session, ticket)
    if found is None:
        return False
    target = found.stage
    if is_gate_stage(target) and _hold_for_answers(session, orch_run, ticket, target):
        return True
    if not target.required_inputs:
        return False
    missing = missing_inputs(session, ticket, target)
    if not missing:
        return False
    record_inputs_missing(session, ticket, target.key, missing)
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld("An agent turn on this stage cannot supply its own input."),
        stage_key=target.key,
        message=block_line(target.key, missing),
        declared=BlockKind.DECISION,
        options=options_for_missing(
            [entry.input for entry in missing], found.stages, found.statuses, target.key
        ),
    )
    return True


def _hold_for_answers(
    session: Session, orch_run: OrchestrationRun, ticket: Ticket, gate: WorkflowStageDef
) -> bool:
    """Hold the gate, unspawned, while agents' questions wait for the operator.

    The gate's own completion holds too (`stage_verdict`); this spares the gate
    agent's turn when the answer is already known to be "not yet".
    """
    detail = gate_hold_detail(session, ticket)
    if not detail:
        return False
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld("No agent turn can answer the operator's questions."),
        stage_key=gate.key,
        message=detail,
        declared=BlockKind.ANSWERS,
    )
    return True
