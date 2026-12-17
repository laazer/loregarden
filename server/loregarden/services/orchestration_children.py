"""Agent runs left in flight under an orchestration run that has ended.

Moved out of `OrchestrationCallbackService`, which finishes the orchestration
run and calls this; the rule for what happens to its children stands alone.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    ProcessState,
    RunStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.capacity.capacity_errors import CAPACITY_UNAVAILABLE_PREFIX
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.process_identity import liveness
from loregarden.services.runs.run_cancellation import STOPPED_OUTCOMES, stop_with_orchestration
from loregarden.services.runs.run_interruption import ORPHAN_OF_TERMINAL_ORCH_MESSAGE
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _in_flight_children(session: Session, orch_run: OrchestrationRun) -> list[AgentRun]:
    return list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.orchestration_run_id == orch_run.id)
            .where(col(AgentRun.status).in_(list(IN_PROGRESS_RUN_STATUSES)))
        ).all()
    )


def stop_children_of_cancelled(session: Session, orch_run: OrchestrationRun) -> list[str]:
    """Stop the agents of a cancelled orchestration; one line per run left running.

    A cancel is the operator saying stop, so a live process is not "somebody
    working" the way it is under a finished one (757): its process group is
    signalled, after `stop_detached_process` vouches the pid is still that
    run's. The orchestration is flagged too, so its driver, if it is still
    waiting on the stage, reads the end as a cancel rather than a pause.

    What could not be stopped is written onto the orchestration's own
    ``error_message`` as well as logged, so the caller's reply says so.
    """
    if orch_run.status is not OrchestrationRunStatus.CANCELLED:
        return []
    if orch_run.cancel_requested_at is None:
        orch_run.cancel_requested_at = utcnow()
        session.add(orch_run)
        session.commit()
    unstopped: list[str] = []
    for child in _in_flight_children(session, orch_run):
        outcome = stop_with_orchestration(session, child, orch_run_code=orch_run.run_code)
        if outcome in STOPPED_OUTCOMES:
            continue
        unstopped.append(
            f"agent run {child.run_code} (pid {child.agent_pid}) was not stopped: {outcome.value}"
        )
    if unstopped:
        note = "; ".join(unstopped)
        orch_run.error_message = (
            f"{orch_run.error_message}; {note}" if orch_run.error_message else note
        )
        session.add(orch_run)
        session.commit()
    return unstopped


def fail_in_flight_children(
    session: Session, orch: OrchestrationService, orch_run: OrchestrationRun
) -> None:
    """Fail leftover agent runs so they stop reading as live work.

    A run left in flight because the orchestration ended on a capacity wait
    never started: it is the run that waited. It is failed with that
    message, not the generic orphan one, so the run's own record names the
    cause. Recorded as an orphan, lg-milestone-that-1425's spec runs read as
    "parent orchestration is already terminal" and sent the triage agent
    looking for a dead driver instead of a full machine.
    """
    stderr = (
        orch_run.error_message
        if orch_run.error_message.startswith(CAPACITY_UNAVAILABLE_PREFIX)
        else ORPHAN_OF_TERMINAL_ORCH_MESSAGE
    )
    for child in _in_flight_children(session, orch_run):
        state = liveness(child.agent_pid, child.agent_pid_identity)
        if state is not ProcessState.GONE:
            # A leftover is a row nobody is working under. A verified-live
            # process is somebody working (757): its row stays, and its own
            # completion — under a parent it will find terminal — says what
            # came of it. The startup reaper skips its parent for the same
            # reason; this is the same rule at the other end of the edge.
            # A pid `ps` could not answer about is spared the same way (862);
            # the lease reaper settles it once it is knowably gone.
            logger.warning(
                "Not failing agent run %s under terminal orchestration %s: pid %s is %s",
                child.run_code,
                orch_run.run_code,
                child.agent_pid,
                "still its process" if state is ProcessState.ALIVE else "of unknown state",
            )
            continue
        orch.complete_run(
            child,
            status=RunStatus.FAILED,
            stderr=stderr,
            advance_workflow=False,
        )
