"""The drivers' half of `stage_readiness`: block a ticket whose next stage lacks an input.

Apart from `stage_readiness` because blocking goes through
`orchestration_callbacks`, which imports `orchestration`, and `orchestration`
imports `stage_readiness` for the check at `start_run`.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    BlockOrigin,
    HumanActionTier,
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
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.stages.stage_readiness import (
    block_line,
    missing_inputs,
    record_inputs_missing,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import next_executable_stage, parse_stage_map
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.workspace_readiness import ticket_gaps
from sqlmodel import Session


def workspace_hold_lead(workspace_slug: str) -> str:
    """How a workspace readiness hold's message begins.

    `workspace_hold_invariant` finds the holds still standing by it, so the
    writer below and that detector share one spelling.
    """
    return f"Workspace {workspace_slug} needs "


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
    if _hold_for_workspace(session, orch_run, ticket, found):
        return True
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


def _hold_for_workspace(
    session: Session, orch_run: OrchestrationRun, ticket: Ticket, found: _NextStage
) -> bool:
    """Hold, unspawned, on what the workspace is missing (`workspace_readiness`).

    One block naming every missing piece and its fix, so the operator fixes them
    in one pass rather than meeting them one stage at a time. No repair turn:
    an agent on this ticket cannot fix the workspace's settings or commit to its
    repository. The prepared action files the human-action card a control-plane
    block otherwise never gets.
    """
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return False
    gaps = ticket_gaps(
        session,
        workspace,
        resolve_workspace_root(workspace),
        ticket,
        found.stages,
        found.statuses,
    )
    if not gaps:
        return False
    lines = "\n".join(f"- {gap.line()}" for gap in gaps)
    # The lead is what a clamped one-line summary keeps, so it carries the count
    # and the kinds; the card's impact carries every line.
    kinds = ", ".join(dict.fromkeys(gap.check.label for gap in gaps))
    fixes = "1 fix" if len(gaps) == 1 else f"{len(gaps)} fixes"
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld(
            "only a person can fix the workspace; an agent turn on this ticket cannot"
        ),
        stage_key=found.stage.key,
        message=(
            f"{workspace_hold_lead(workspace.slug)}{fixes} ({kinds}) before "
            f"{ticket.external_id}'s '{found.stage.key}' can run.\n{lines}\n"
            "Fix these and the ticket resumes by itself; a file counts once it is on the base branch."
        ),
        prepared_action=PreparedAction(
            tier=HumanActionTier.MANUAL,
            attempted=(
                "The workspace readiness preflight checked the repo path, the gate "
                "commands and the visual declarations before dispatching any agent."
            ),
        ),
        declared=BlockKind.HUMAN_ACTION,
    )
    session.refresh(ticket)
    return True
