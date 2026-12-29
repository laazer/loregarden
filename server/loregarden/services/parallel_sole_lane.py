"""A parallel stage blocks when a lane says it is blocked and none rejects the work.

A lane that reports `blocked` stopped; it did not judge the work. Read as a
rejection, it sends the ticket back to be reworked over something no lane said
was wrong, and spends a round of `MAX_REWORK_REROUTES` doing it. blobert's
playtester reporting that the game would not start sent the ticket to the
implementer, who had nothing to fix; lmkr-proof-three-160's visual_qa lens
reported `blocked` five rounds running on exhausted host and Docker capacity
while its other three lenses passed, and the cap then paused the ticket "for a
human" with nothing for a person to decide.

So the question is not how many lanes the stage has — it is whether any lane
rejected on the merits. When none did, the blocked lane's word settles the
stage as a single agent's does: a decision becomes a question in the inbox, a
harness failure gets its repair turn, the rest wait. A fail or needs_rework
from any lane still outranks it and is rerouted with its feedback.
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
from sqlmodel import Session

#: A lane's verdict *about the work*. Only these may send it back for rework;
#: `blocked` is the lane saying it could not reach a verdict at all.
_MERITS_REJECTION_STATUSES = frozenset(
    {StageReportStatus.FAIL.value, StageReportStatus.NEEDS_REWORK.value}
)


def _blocking_report(reports: list[StageReport | None]) -> StageReport | None:
    """The first lane that reported `blocked`, or None when a lane rejected the work.

    A `tickets` wait is not this module's business: `dependency_hold` has
    already linked them, and the stage holds rather than blocks.
    """
    if any(
        report is not None and report.status in _MERITS_REJECTION_STATUSES for report in reports
    ):
        return None
    return next(
        (
            report
            for report in reports
            if report is not None
            and report.status == StageReportStatus.BLOCKED
            and report.blocked_kind is not BlockKind.TICKETS
        ),
        None,
    )


def block_on_blocked_lane(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    reports: list[StageReport | None],
    message: str,
) -> tuple[bool, str] | None:
    """Block the stage on a lane's `blocked` report, or None when it is not that.

    Returns what `reconcile_parallel_stage` does: whether the caller need not
    block, which is so once a repair turn is armed. A wait on other tickets is
    not handled here; `dependency_hold` has already linked them.
    """
    report = _blocking_report(reports)
    if report is None:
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


__all__ = ["block_on_blocked_lane"]
