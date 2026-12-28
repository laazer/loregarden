"""A parallel stage with one lane blocks when that lane says it is blocked.

Among several reviewers a `blocked` report is one opinion, and the stage reads
it as a rejection: the ticket goes back to be reworked. A stage with one lane
has nobody else to ask. blobert's playtester reporting that the game would not
start sent the ticket to the implementer, who had nothing to fix. Here the
lane's word settles the stage as a single agent's does: a decision becomes a
question in the inbox, a harness failure gets its repair turn, the rest wait.
"""

from __future__ import annotations

from loregarden.models.domain import (
    BlockKind,
    BlockOrigin,
    OrchestrationRun,
    StageReportStatus,
    StageStatus,
    Ticket,
)
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session


def block_on_sole_lane(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    reports: list[StageReport | None],
    message: str,
) -> tuple[bool, str] | None:
    """Block the stage on its only lane's `blocked` report, or None when it is not that.

    Returns what `reconcile_parallel_stage` does: whether the caller need not
    block, which is so once a repair turn is armed. A wait on other tickets is
    not handled here; `dependency_hold` has already linked them.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    lanes = next((stage.parallel_agents for stage in stages if stage.key == stage_key), [])
    if len(lanes) != 1 or len(reports) != 1:
        return None
    report = reports[0]
    if (
        report is None
        or report.status != StageReportStatus.BLOCKED
        or report.blocked_kind is BlockKind.TICKETS
    ):
        return None
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.AGENT,
        repair=RepairPolicy.offer(),
        stage_key=stage_key,
        message=report.reroute_context or message,
        declared=report.blocked_kind,
        options=report.options,
    )
    session.refresh(ticket)
    return ticket.workflow_stage_status is not StageStatus.BLOCKED, message


__all__ = ["block_on_sole_lane"]
