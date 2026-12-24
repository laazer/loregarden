"""Re-run a gate that could not run, once the machine is clear, without its agent.

`unrun_gate_park` parks a stage whose transition gate never ran. This is the
other half: on the reconcile timer, a parked stage whose retry is due is set
DONE again and its drive restarted. The builtin driver asks `owed_gate` before
it picks a stage, finds the gate owed (a gate with no verdict never settles),
and runs the gate alone: a pass carries the ticket on to its next stage, a
finding goes to the stage's agent as any failing gate does, and a gate that
still cannot run parks the stage again.

**Why not the resume every other parked stage gets.** `requeue_and_plan_resume`
puts the stage back to PENDING, which re-runs its agent: a full CLI run of a
stage that already passed, to retry a gate the agent cannot affect. That was the
cost behind every one of the eleven unrun-gate blocks measured (2026-11-06 to
11-25). Re-running only the gate needs the stage DONE and nothing else, because
the owed-gate check already exists for a stage that finished with no driver.

**When the machine is clear.** Every gate command runs under a capacity lease,
so a retry into a line with waiters starts the same wait again: nothing is
retried while any lease waits (`capacity_block_resume.line_is_clear`, the same
probe). A missing tool has no such probe, so the retry also waits out a backoff
from the gate's last attempt (`RETRY_BACKOFF`, doubling per retry).

**Bounded.** Each retry is charged to the stage's transient-retry budget, so a
broken environment stops after `max_transient_retries`, where the block already
says a person is needed and the doctor names it (`doctor_unrun_gates`).

Only a ticket the builtin driver was carrying is resumed here, and only when the
gate is owed for the stage's own last run: a later run, an external harness, or
a drive a person cancelled leaves the ticket as it is, for a person.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime

from loregarden.models.domain import (
    InvariantReentry,
    OrchestrationDriver,
    OrchestrationRunStatus,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity_block_resume import line_is_clear
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_recovery import (
    InterruptionResume,
    admit_resumes,
    latest_orchestration_run,
    resume_plan,
    schedule_interrupted_resumes,
)
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.owed_gate import owed_gate
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from loregarden.services.stages.stage_transient_retry import record_transient_retry
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.unrun_gate_park import (
    UNRUN_GATE_RETRY_REASON,
    UnrunGatePark,
    parked_unrun_gates,
)
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session

logger = logging.getLogger(__name__)

RESUME_REASON = (
    "The gate that could not run is re-run on its own now the machine is clear; the "
    "stage's agent already passed and is not re-run."
)


def _carried_by_builtin_driver(session: Session, ticket: Ticket) -> bool:
    """Whether the builtin driver was carrying the ticket and nobody stopped it."""
    previous = latest_orchestration_run(session, ticket)
    return (
        previous is not None
        and previous.driver is OrchestrationDriver.BUILTIN_AUTOPILOT
        and previous.cancel_requested_at is None
        and previous.status is not OrchestrationRunStatus.CANCELLED
    )


def _gate_owed_once_done(session: Session, park: UnrunGatePark) -> bool:
    """Whether, with the stage DONE again, the driver would run exactly its gate."""
    instance, stages = OrchestrationService(session)._resolve_stages(park.ticket)
    if instance is None or not stages:
        return False
    stage_map = {**parse_stage_map(instance, stages), park.stage_key: StageStatus.DONE}
    owed = owed_gate(session, park.ticket, stages, stage_map)
    return owed is not None and owed.stage.key == park.stage_key


def _resumable(session: Session, park: UnrunGatePark, now: datetime) -> bool:
    return (
        not park.budget.exhausted
        and park.due_at <= now
        and not park.ticket.state_locked
        and find_active_orchestration_run(session, park.ticket.id) is None
        and _carried_by_builtin_driver(session, park.ticket)
        and _gate_owed_once_done(session, park)
    )


def due_unrun_gates(session: Session, *, now: datetime | None = None) -> list[UnrunGatePark]:
    """Parked unrun gates whose retry is due, with budget left, on a clear machine."""
    now = now or utcnow()
    candidates = [park for park in parked_unrun_gates(session) if _resumable(session, park, now)]
    # Asked once, and only when something could be resumed.
    if not candidates or not line_is_clear(session):
        return []
    return candidates


def due_unrun_gate_violations(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=park.ticket.id,
            ticket_id=park.ticket.id,
            entered_at=park.due_at,
            detail=(
                f"blocked on '{park.stage_key}', whose gate could not run; the machine is clear "
                f"and its retry is due ({park.budget.spent} of {park.budget.limit} spent)"
            ),
        )
        for park in due_unrun_gates(session)
    ]


def _reopen_at_gate(session: Session, park: UnrunGatePark) -> None:
    """Set the stage DONE and clear its block, so the next drive runs its owed gate."""
    ticket = park.ticket
    orch = OrchestrationService(session)
    instance, stages = orch._resolve_stages(ticket)
    set_stage_status(ticket, instance, stages, park.stage_key, StageStatus.DONE)
    choose(session, ticket, TicketState.IN_PROGRESS, actor="orchestrator")
    ticket.blocking_issues = ""
    ticket.next_status = ""
    ticket.block_kind = None
    ticket.revision += 1
    ticket.last_updated_by = "orchestrator"
    session.add(instance)
    session.add(ticket)
    record_transient_retry(
        session,
        ticket.id,
        park.stage_key,
        run_id="",
        reason=UNRUN_GATE_RETRY_REASON,
        message=(
            f"The gate at '{park.stage_key}' could not run; the machine is clear, so the gate "
            f"alone is re-run (retry {park.budget.spent + 1} of {park.budget.limit})."
        ),
    )
    # The history rail's record that the block cleared, and why; `requeued` is
    # the decision it renders as "requeued by <actor>: <reason>".
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.REQUEUED,
        stage_key=park.stage_key,
        reason=RESUME_REASON,
        evidence={"actor": "orchestrator", "gate_only": True},
    )
    session.commit()


def resume_due_unrun_gates(session: Session, violations: Sequence[Violation]) -> int:
    """Re-open each still-due parked stage at its gate and restart its drive."""
    wanted = {violation.subject_id for violation in violations}
    plans: list[tuple[Ticket, InterruptionResume]] = []
    for park in due_unrun_gates(session):
        if park.ticket.id not in wanted:
            continue
        # Planned before anything is touched: a stage re-opened with no drive
        # behind it would read in progress with nothing running it.
        plan = resume_plan(session, park.ticket, latest_orchestration_run(session, park.ticket))
        if plan is None:
            # `_carried_by_builtin_driver` held a moment ago, and a builtin drive
            # always earns a plan, so the world moved; the park stays as it was.
            logger.warning(
                "%s: the gate at '%s' was due a retry but no drive could be planned; it "
                "stays parked for the next pass",
                park.ticket.external_id,
                park.stage_key,
            )
            continue
        _reopen_at_gate(session, park)
        plans.append((park.ticket, plan))
    requests, handled = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    if handled:
        logger.warning(
            "Machine clear; re-running %d gate(s) that could not run, with no agent run "
            "(%d started now): %s",
            len(handled),
            len(requests),
            ", ".join(handled),
        )
    return len(handled)


UNRUN_GATES_RETRY = Invariant(
    name="unrun_gates_retry_when_the_machine_clears",
    ticket="lg-tickets-reach-2977",
    statement=(
        "no stage parked on a gate that could not run stays parked, with nothing driving it, "
        "once its retry is due, the machine is clear and retries remain"
    ),
    detect=due_unrun_gate_violations,
    repair=resume_due_unrun_gates,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 5),
    expected_because=(
        "the environment fails legitimately under a gate: a capacity line stalls behind long "
        "holders, a parent lease cannot cover its child, a tool goes missing from PATH"
    ),
)
