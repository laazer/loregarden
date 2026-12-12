"""Invariant: a drive the control plane killed between two stages carries on.

blob-nightly-canary-2-238, 2026-12-07: `ui-design` finished at 07:09 and the
builtin driver died advancing past it. Releasing the gate's capacity lease hit
`database is locked`, and the run boundary then tried to block the ticket on the
same failed session, which raised again. The lease sweep failed the run, the
lane was released, and the ticket sat at a finished `ui-design` for eight hours
until the canary timed out. lg-run-durability-3087 and lg-workflow-integrity-3069
sat the same way after a restart on 2026-12-08 failed their runs seconds after
`implement` succeeded: boot recovery (`resume_interrupted_orchestrations`)
resumes only tickets blocked by the interruption, and a stage that had already
finished was never blocked.

So an open ticket whose current stage is done (or re-armed PENDING for a
transient retry of its last run, which the lease sweep leaves for a driver a
restart then fails: lg-workflow-integrity-3274), whose latest orchestration was a
builtin drive the control plane itself failed (an interruption or an expired
lease, never a person's cancel), and that nothing drives or waits to drive, is
queued to continue on that run's terms: the continuation a reload yield and an
orphaned driver already get (`reload_yield.queue_continuation`).

EXPECTED, not DEFECT: every restart, and every driver thread that dies, can end
a drive between two stages, and repairing it is the guard.

Not this invariant's: a stage left reading running (`running_stages_have_a_live_run`),
a run still active with no driver (`orchestrations_outlive_no_driver`), or a
ticket whose drives keep expiring having started nothing (`idle_tickets_are_held`,
which a person resolves, so it is skipped here rather than queued again).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    InvariantReentry,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    StageStatus,
    Ticket,
)
from loregarden.services.idle_orchestrations import IDLE_RUN_LIMIT, OPENABLE_STATES, idle_streak
from loregarden.services.interruption_messages import (
    INTERRUPTED_RUN_MESSAGE,
    ORCHESTRATION_LEASE_EXPIRED_PREFIX,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.queue_history import LIVE_STATUSES
from loregarden.services.reload_yield import Continuation, queue_continuation
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from loregarden.services.stages.stage_transient_retry import armed_for_run
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The control plane's own ways of ending a drive. A run failed for any other
#: reason blocked its ticket, or was failed by a person, and is not resumed here.
_CONTROL_PLANE_FAILURES = (INTERRUPTED_RUN_MESSAGE, ORCHESTRATION_LEASE_EXPIRED_PREFIX)

#: A queue entry in one of these already owes the ticket a drive. A paused one
#: is a person's hold, which a second entry would walk around.
_PENDING_QUEUE_STATUSES = (*LIVE_STATUSES, QueuePosition.PAUSED)


def _latest_run(session: Session, ticket: Ticket) -> OrchestrationRun | None:
    return session.exec(
        select(OrchestrationRun)
        .where(OrchestrationRun.ticket_id == ticket.id)
        .order_by(col(OrchestrationRun.created_at).desc())
    ).first()


def _killed_by_the_control_plane(run: OrchestrationRun) -> bool:
    return (
        run.status is OrchestrationRunStatus.FAILED
        and run.driver is OrchestrationDriver.BUILTIN_AUTOPILOT
        and run.external_harness is None
        and run.cancel_requested_at is None
        and run.error_message.startswith(_CONTROL_PLANE_FAILURES)
    )


def _ran_since(session: Session, ticket: Ticket, run: OrchestrationRun) -> bool:
    """Whether an agent run started on ``ticket`` after ``run`` ended.

    The cursor stays on a finished stage after every advance
    (`workflow_state.next_executable_stage`), so a done stage alone does not say
    the drive died there. A stage somebody ran by hand afterwards means the
    failed drive is no longer the last word on the ticket.
    """
    if run.finished_at is None:
        return False
    return (
        session.exec(
            select(AgentRun.id)
            .where(AgentRun.ticket_id == ticket.id)
            .where(col(AgentRun.created_at) > run.finished_at)
        ).first()
        is not None
    )


def _queued(session: Session, ticket: Ticket) -> bool:
    return (
        session.exec(
            select(QueuedRun.id)
            .where(QueuedRun.ticket_id == ticket.id)
            .where(col(QueuedRun.status).in_(_PENDING_QUEUE_STATUSES))
        ).first()
        is not None
    )


def _rearmed_for_its_last_run(session: Session, ticket: Ticket) -> bool:
    """Whether ``ticket``'s PENDING stage was re-armed for a transient retry of its last run.

    `rearmed_for_transient_retry` leaves the stage PENDING "for the driver still
    holding it"; a restart that fails that drive leaves nobody to re-dispatch it
    (lg-workflow-integrity-3274). Not "is the stage PENDING": a cancelled run also
    leaves it PENDING, and continuing there would restart work a person stopped.
    """
    stage_key = ticket.workflow_stage_key
    if ticket.workflow_stage_status is not StageStatus.PENDING or not stage_key:
        return False
    last = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id)
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    return (
        last is not None
        and last.stage_key == stage_key
        and armed_for_run(session, ticket.id, stage_key, last.id)
    )


def _stranded_drive(session: Session, ticket: Ticket) -> OrchestrationRun | None:
    """The failed run that left ``ticket`` between stages, or None if it is not stranded."""
    if ticket.state not in OPENABLE_STATES:
        return None
    if ticket.workflow_stage_status is not StageStatus.DONE and not _rearmed_for_its_last_run(
        session, ticket
    ):
        return None
    run = _latest_run(session, ticket)
    if run is None or not _killed_by_the_control_plane(run):
        return None
    if find_active_orchestration_run(session, ticket.id) is not None or _queued(session, ticket):
        return None
    if _ran_since(session, ticket, run):
        return None
    if len(idle_streak(session, ticket.id)) >= IDLE_RUN_LIMIT:
        return None
    return run


def _candidates(session: Session) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket)
            .where(col(Ticket.state).in_(OPENABLE_STATES))
            .where(col(Ticket.workflow_stage_status).in_([StageStatus.DONE, StageStatus.PENDING]))
        ).all()
    )


def stranded_drives(session: Session) -> list[Violation]:
    """Entered when the control plane failed the drive."""
    found: list[Violation] = []
    for ticket in _candidates(session):
        run = _stranded_drive(session, ticket)
        if run is None:
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=run.finished_at,
                detail=(
                    f"{ticket.external_id} is at `{ticket.workflow_stage_key}` "
                    f"({ticket.workflow_stage_status.value}) and {run.run_code} failed "
                    "before dispatching it, with nothing queued: "
                    f"{run.error_message[:120]}"
                ),
            )
        )
    return found


def continue_stranded_drives(session: Session, violations: Sequence[Violation]) -> int:
    """Queue each still-stranded ticket to continue on its failed run's terms."""
    continued: list[str] = []
    for violation in violations:
        ticket = session.get(Ticket, violation.subject_id)
        if ticket is None:
            continue
        # Re-checked: the world may have moved since detect.
        run = _stranded_drive(session, ticket)
        if run is None:
            continue
        queue_continuation(session, run, ticket, Continuation(nested=False, max_stages=None))
        continued.append(ticket.external_id)
    if continued:
        logger.warning(
            "Queued %d ticket(s) to continue past a finished stage after the control "
            "plane failed their drive: %s",
            len(continued),
            ", ".join(continued),
        )
    return len(continued)


FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES = Invariant(
    name="failed_drives_continue_past_finished_stages",
    ticket="lg-workflow-integrity-3220",
    statement=(
        "no open ticket sits at a finished stage, or a stage re-armed for a transient "
        "retry, after the control plane failed its builtin drive, with nothing driving "
        "it or queued to"
    ),
    detect=stranded_drives,
    repair=continue_stranded_drives,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 9),
    expected_because=(
        "a restart, or a driver thread that dies, can end a drive after one stage "
        "finished and before the next began"
    ),
)
