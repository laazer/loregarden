"""Cooperative cancellation for in-flight agent and orchestration runs.

Runs execute on fire-and-forget daemon threads; there is no process-handle
registry the API can signal. Cancellation is therefore a DB flag — the same
shape as run steering — that the permission bridge, print-mode CLI loop, and
builtin orchestrator poll with their own short-lived sessions so they see the
API's commit.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    RunStatus,
)
from loregarden.models.domain.process_enums import DetachedStopOutcome, ProcessState
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services import approval_state
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.process_identity import liveness
from loregarden.services.runs import run_state
from loregarden.services.runs.external_lease import settle_external_run
from loregarden.services.runs.run_detached_stop import stop_detached_process
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_CANCELLABLE_ORCH_STATUSES = frozenset(
    {OrchestrationRunStatus.QUEUED, OrchestrationRunStatus.RUNNING}
)


def cancel_refusal(run: AgentRun | None) -> str:
    """Why this run cannot be cancelled, or "" when it can be."""
    if run is None:
        return "Run not found."
    if run.status not in UNFINISHED_RUN_STATUSES:
        return f"Run is {run.status.value.lower()}, so there is nothing to cancel."
    if run.cancel_requested_at is not None:
        return "Cancel already requested."
    return ""


def orchestration_cancel_refusal(orch_run: OrchestrationRun | None) -> str:
    """Why this orchestration cannot be cancelled, or "" when it can be."""
    if orch_run is None:
        return "Orchestration run not found."
    if orch_run.status not in _CANCELLABLE_ORCH_STATUSES:
        return f"Orchestration is {orch_run.status.value.lower()}, so there is nothing to cancel."
    if orch_run.cancel_requested_at is not None:
        return "Cancel already requested."
    return ""


def cancel_requested(run_id: str) -> bool:
    """Whether the API has asked this agent run to stop.

    Opens its own short-lived session: the API commits from a different
    connection, and the session driving the run may sit in a transaction old
    enough never to see that write.
    """
    with Session(engine) as session:
        run = session.get(AgentRun, run_id)
        return bool(run and run.cancel_requested_at is not None)


def orchestration_cancel_requested(orch_run_id: str) -> bool:
    """Whether the API has asked this orchestration run to stop.

    Same fresh-session pattern as ``cancel_requested``.
    """
    with Session(engine) as session:
        orch_run = session.get(OrchestrationRun, orch_run_id)
        return bool(orch_run and orch_run.cancel_requested_at is not None)


def request_cancel(session: Session, run: AgentRun) -> AgentRun:
    """Record a cancel request. Raises ValueError when the run cannot take one.

    Two kinds of run are settled inside this request rather than left to a
    supervisor: a QUEUED row whose starter never ran, and an externally-harnessed
    run. Both for the identical stated reason — nothing will poll the flag for
    them — and for both the alternative is a row left in flight behind a request
    nobody can acknowledge, which is what `RunSteerComposer` latches "Stopping…"
    on until `isActive` goes false.
    """
    refusal = cancel_refusal(run)
    if refusal:
        raise ValueError(refusal)

    run.cancel_requested_at = datetime.now(timezone.utc)
    session.add(run)

    if run.status == RunStatus.QUEUED:
        _drop_queued_run(session, run.id)
        session.commit()
        session.refresh(run)
        if _is_chat_turn(run):
            return _cancel_queued_chat_turn(session, run)
        # Nothing will poll the flag for a never-started queue row — settle now
        # so the stage returns to PENDING via the CANCELLED completion branch.
        return OrchestrationService(session).complete_run(
            run,
            status=RunStatus.CANCELLED,
            stderr="Cancelled by operator",
        )

    if run.status == RunStatus.AWAITING_PERMISSION:
        _reject_pending_approvals(session, run.id)

    session.commit()
    session.refresh(run)

    if run.external_harness is not None:
        # The QUEUED arm's reason, for the same reason: nothing will poll this
        # flag. A harness runs in someone else's terminal, so there is no cancel
        # poll and no process here to signal — before this the press recorded a
        # request that could never be acknowledged, and the next press answered
        # "Cancel already requested." about it. The press is the only chance to
        # settle it, so it settles it here, through the core
        # `finish_external_stage` uses: a member of a parallel stage is ended
        # without routing the stage off its one lane.
        #
        # `renew_lease=False`: the harness is what stopped, and renewing its
        # orchestration lease would hold the lane for a further
        # ORCHESTRATION_LEASE past the stop.
        return settle_external_run(
            session,
            run,
            status=RunStatus.CANCELLED,
            stderr="Cancelled by operator",
            renew_lease=False,
        ).run

    # 471. The flag alone reaches only a supervisor that owns the pipe. Since
    # 317 the agent is in its own session, and since 470 it can outlive the
    # process that spawned it — so a stop served by any other server process
    # would set a flag nobody acts on. Signalling here makes stop work from
    # whichever process happens to answer.
    #
    # `_check_cancel` still runs in a supervising process and still kills its
    # own child; a run whose supervisor is alive is simply stopped by whichever
    # gets there first, and the second finds a process already gone.
    outcome = stop_detached_process(run)
    if outcome is DetachedStopOutcome.NOT_OURS:
        logger.warning(
            "Stop for run %s recorded, but its pid now belongs to another process; "
            "nothing was signalled",
            run.run_code,
        )
    return run


#: A queued chat turn's stderr once a cancel ends it before its starter ran.
QUEUED_CHAT_TURN_CANCELLED = "Cancelled by operator before the turn started"


def _is_chat_turn(run: AgentRun) -> bool:
    """A Baxter chat turn (ticket triage, branch triage, Home chat): the triage agent's run."""
    # Imported here: triage_service reaches the permission bridge, which imports this module.
    from loregarden.services.triage_service import TRIAGE_AGENT_ID

    return run.agent_id == TRIAGE_AGENT_ID


def _cancel_queued_chat_turn(session: Session, run: AgentRun) -> AgentRun:
    """End a chat turn its starter has not run, without `complete_run`.

    `complete_run`'s tail routes the ticket's workflow off the run's verdict, and
    a chat turn is a side channel that must not move it (`triage_run_service`).
    Claimed by compare-and-swap: the starter may be claiming the same row for
    ``running``. Whichever loses sees the other's status; a starter that loses
    skips the turn and settles its reply.
    """
    if not run_state.claim(
        session, run, RunStatus.CANCELLED, caller="run_cancellation.request_cancel"
    ):
        session.refresh(run)
        return run
    run.stderr = QUEUED_CHAT_TURN_CANCELLED
    # What complete_run's backstop would do: nothing ran, so nothing was spent.
    ensure_terminal_usage_status(session, run)
    run_state.stamp_claimed(run, failure_text=run.stderr, caller="run_cancellation.request_cancel")
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def request_orchestration_cancel(session: Session, orch_run: OrchestrationRun) -> OrchestrationRun:
    """Record a cancel request on an orchestration run."""
    refusal = orchestration_cancel_refusal(orch_run)
    if refusal:
        raise ValueError(refusal)

    orch_run.cancel_requested_at = datetime.now(timezone.utc)
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    return orch_run


#: Outcomes under which the agent's process is known not to be running any more.
STOPPED_OUTCOMES = frozenset({DetachedStopOutcome.SIGNALLED, DetachedStopOutcome.ALREADY_GONE})


def stop_with_orchestration(
    session: Session, run: AgentRun, *, orch_run_code: str
) -> DetachedStopOutcome:
    """Stop an agent run because its orchestration was cancelled, then settle it.

    `complete_orchestration` with ``cancelled`` ended the orchestration row and
    nothing else: the run's own flag was never set, so neither its cancel poll
    nor the stop signal ever reached the agent, and `fail_in_flight_children`
    spares a live process by design (757). orch_491039's planner ran on for
    minutes after its orchestration read cancelled.

    The flag is set first, so a supervisor that wins the race to settle it
    settles it CANCELLED too, and `stopped_runs_do_not_stay_in_flight` owns
    a run this cannot stop. Settled here only when its process is known gone
    (signalled, exited, or its pid now a stranger's): an agent that could not
    be stopped, or one `ps` could not answer about, stays in flight under that
    invariant, and the returned outcome says so.
    """
    if run.cancel_requested_at is None:
        run.cancel_requested_at = datetime.now(timezone.utc)
        session.add(run)
    if run.status == RunStatus.QUEUED:
        _drop_queued_run(session, run.id)
    elif run.status == RunStatus.AWAITING_PERMISSION:
        _reject_pending_approvals(session, run.id)
    session.commit()
    session.refresh(run)

    outcome = stop_detached_process(run)
    if outcome is DetachedStopOutcome.NOT_OURS and (
        liveness(run.agent_pid, run.agent_pid_identity) is ProcessState.GONE
    ):
        # A stranger holds the pid now: nothing was signalled, rightly, and the
        # run's own process is gone, which is the same fact `fail_in_flight_children`
        # settles on. A `ps` that could not answer is UNKNOWN, and stays in flight.
        outcome = DetachedStopOutcome.ALREADY_GONE
    if outcome not in STOPPED_OUTCOMES:
        logger.warning(
            "Orchestration %s was cancelled but its agent run %s (pid %s) was not stopped: %s",
            orch_run_code,
            run.run_code,
            run.agent_pid,
            outcome.value,
        )
        return outcome
    session.refresh(run)
    if run.status in UNFINISHED_RUN_STATUSES:
        stderr = f"Cancelled with its orchestration {orch_run_code}"
        if run.external_harness is not None:
            # This is the path a harness row actually takes here: it has no
            # agent_pid, so the stop above answers ALREADY_GONE — a stopped
            # outcome — and the settlement runs. A bare complete_run carries
            # advance_workflow=True, which routes a parallel stage off this one
            # lane's verdict and resets its siblings' committed work; the core
            # is what holds that rule. renew_lease=False: the harness is what
            # stopped, so renewing its orchestration lease would hold the lane
            # for a further ORCHESTRATION_LEASE past the cancel.
            settle_external_run(
                session,
                run,
                status=RunStatus.CANCELLED,
                stderr=stderr,
                renew_lease=False,
            )
        else:
            OrchestrationService(session).complete_run(
                run,
                status=RunStatus.CANCELLED,
                stderr=stderr,
            )
    return outcome


def settle_stopped_before_start(session: Session, run: AgentRun) -> AgentRun:
    """Settle CANCELLED a run stopped before its agent started (`RunStoppedBeforeStart`).

    No executor ran, so nothing else will: left alone the row reads RUNNING
    until the lease sweep fails it. Settled through the CANCELLED completion
    branch, so the stage returns to PENDING with no block, as a stop mid-run does.
    """
    session.refresh(run)
    if run.status not in UNFINISHED_RUN_STATUSES:
        return run
    stderr = "Cancelled by operator while it waited for capacity; no agent was started"
    if run.external_harness is not None:
        # Whether a harness checkout can wait for capacity at all is not decided
        # here, and is why this carries the kind's branch rather than leaving it
        # out: if it can, settling it bare would route its whole parallel stage.
        return settle_external_run(
            session,
            run,
            status=RunStatus.CANCELLED,
            stderr=stderr,
            renew_lease=False,
        ).run
    return OrchestrationService(session).complete_run(
        run,
        status=RunStatus.CANCELLED,
        stderr=stderr,
    )


def _drop_queued_run(session: Session, run_id: str) -> None:
    """Remove a parallel-queue row if this agent run is waiting for a slot."""
    queued = session.exec(select(QueuedRun).where(QueuedRun.run_id == run_id)).first()
    if queued:
        session.delete(queued)
        logger.info("Removed queued run %s from parallel queue on cancel", run_id)


def _reject_pending_approvals(session: Session, run_id: str) -> None:
    """Clear dangling inbox rows so a cancelled AWAITING_PERMISSION run does not
    leave a permission prompt that can never be answered."""
    pending = session.exec(
        select(Approval).where(
            Approval.run_id == run_id,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).all()
    now = datetime.now(timezone.utc)
    for approval in pending:
        approval_state.transition(
            approval, ApprovalStatus.REJECTED, caller="_reject_pending_approvals", at=now
        )
        approval.resolved_by = "cancellation"
        session.add(approval)
