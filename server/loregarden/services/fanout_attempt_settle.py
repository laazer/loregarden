"""Settle a fan-out attempt when its agent run ends, whoever ended it.

A fan-out attempt is one agent run in its own worktree. The attempt's row
reads in flight until something records how the run went, and an attempt left
in flight keeps its group from ever being promotable. The run can end in more
places than the attempt's own thread: the boot reaper fails runs a restart
orphaned, the reattach path completes runs whose detached agent outlived the
server, and an operator can stop one. All of them go through `complete_run`,
so `run_completion.complete_run_tail` calls `settle_fanout_attempt` for every
run that is a fan-out attempt, and the attempt is settled wherever its run was.

The same tail also completes an attempt's run with `advance_workflow=False`
whatever its caller asked for. The stage moves when an attempt is promoted, not
when one of N ends; the boot reaper's default `True` used to block the fan-out's
stage underneath its still-open group.

Kept apart from `stage_fanout_service` (which imports the executor and the
orchestrator) so the completion path can import it without a cycle.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    StageFanoutAttempt,
    StageFanoutAttemptStatus,
    StageReportStatus,
    Worktree,
)
from loregarden.services.git.git_commit_push_service import commit_all_dirty_in
from loregarden.services.stages import stage_fanout_groups as groups
from loregarden.services.stages.stage_report import parse_stage_report
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: An attempt still waiting on its run. PLANNED is not here: a planned attempt
#: has no run yet, and only `launch_fanout` holds it, inside one request.
IN_FLIGHT_ATTEMPT_STATUSES: frozenset[StageFanoutAttemptStatus] = frozenset(
    {
        StageFanoutAttemptStatus.QUEUED,
        StageFanoutAttemptStatus.RUNNING,
        StageFanoutAttemptStatus.AWAITING_PERMISSION,
    }
)

#: Failure details are evidence for a person reading a column, not a log.
_DETAIL_LIMIT = 2000


def in_flight_attempt_for_run(session: Session, run_id: str) -> StageFanoutAttempt | None:
    """The in-flight fan-out attempt this run belongs to, if it is one."""
    return session.exec(
        select(StageFanoutAttempt)
        .where(StageFanoutAttempt.agent_run_id == run_id)
        .where(col(StageFanoutAttempt.status).in_(list(IN_FLIGHT_ATTEMPT_STATUSES)))
    ).first()


def is_fanout_attempt(session: Session, run_id: str) -> bool:
    """Whether this run is a fan-out attempt still waiting to be settled."""
    return in_flight_attempt_for_run(session, run_id) is not None


def settle_fanout_attempt(
    session: Session,
    run: AgentRun,
    *,
    status: RunStatus,
    stdout: str,
    stderr: str,
) -> bool:
    """Commit the attempt's work and record whether it passed. False if `run` is no attempt.

    An attempt passes only when its run succeeded *and* printed a passing stage
    report: an agent that exits cleanly without judging its own work has not
    produced a candidate anyone should promote.
    """
    attempt = in_flight_attempt_for_run(session, run.id)
    if attempt is None:
        return False
    _commit_attempt_work(session, run, attempt.id)

    report = parse_stage_report(stdout or "")
    if (
        status is RunStatus.SUCCEEDED
        and report is not None
        and report.status == StageReportStatus.PASS
    ):
        groups.update_attempt_status(session, attempt.id, StageFanoutAttemptStatus.SUCCEEDED)
        return True
    detail = (stderr or "").strip() or (
        f"agent run ended {status.value} with no stage report"
        if report is None
        else f"stage report status: {report.status}"
    )
    groups.update_attempt_status(
        session,
        attempt.id,
        StageFanoutAttemptStatus.FAILED,
        failure_details=detail[:_DETAIL_LIMIT],
    )
    return True


def _commit_attempt_work(session: Session, run: AgentRun, attempt_id: str) -> None:
    """Commit what the attempt wrote, so there is something to diff and merge.

    Uncommitted work would be invisible to the comparison and lost when the
    losing worktrees are removed.
    """
    worktree = session.get(Worktree, run.worktree_id) if run.worktree_id else None
    if not worktree or not worktree.worktree_path:
        return
    root = Path(worktree.worktree_path)
    if not root.is_dir():
        logger.warning(
            "Fan-out attempt %s: worktree %s is gone, so nothing it wrote can be committed",
            attempt_id,
            worktree.worktree_path,
        )
        return
    try:
        commit_all_dirty_in(root, f"{run.agent_id}: fan-out attempt {attempt_id[:8]}")
    except ValueError as exc:
        logger.warning("Could not commit fan-out attempt %s: %s", attempt_id, exc)
