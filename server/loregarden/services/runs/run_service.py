from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import TypedDict, Unpack

from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.usage_absent import mark_interrupted_usage_if_cli_evidence
from loregarden.core.background import InlineSwitch, start_in_background
from loregarden.core.process_liveness import pid_alive
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    BlockOrigin,
    DispatchSurface,
    HumanActionTier,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    ProcessState,
    RunStatus,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES

# Imported for its side effect: installs the splitter a spec's operation-criteria
# decision calls (`operation_criteria`). Every entry point imports this module.
from loregarden.services import (
    criterion_split_creator,  # noqa: F401
    operation_split,  # noqa: F401
)
from loregarden.services.artifact_service import record_blocking_issue
from loregarden.services.block_settlement import RepairPolicy, settle_block
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.detached_orchestration import forget_detached_for_ticket
from loregarden.services.drain import DRAIN_REFUSED_REASON, is_draining
from loregarden.services.idle_orchestrations import (
    IDLE_RUN_LIMIT,
    OPENABLE_STATES,
    ends_the_limit,
    idle_hold_message,
)
from loregarden.services.interruption_messages import expired_lease_message
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.orchestration_run_start import LIVE_ORCHESTRATION_STATUSES
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.process_identity import liveness
from loregarden.services.runs.external_lease import settle_external_run
from loregarden.services.runs.run_cancellation import settle_stopped_before_start
from loregarden.services.runs.run_capacity import run_capacity
from loregarden.services.runs.run_concurrency import (
    orchestration_lease_expired,
    subtree_orchestration_ids,
)
from loregarden.services.runs.run_interruption import (
    INTERRUPTED_RUN_MESSAGE,
    ORPHAN_OF_TERMINAL_ORCH_MESSAGE,
    STRANDED_STAGE_MESSAGE,
)
from loregarden.services.runs.run_lease import (
    RunStoppedBeforeStart,
    agent_run_lease_expired,
    lease_for,
    supervised,
)
from loregarden.services.runs.run_reattach import runs_to_spare
from loregarden.services.scheduling import set_orchestration_scheduler
from loregarden.services.slot_occupancy import person_wait_with_terminal_agents
from loregarden.services.stages.stage_liveness import stranded_running_tickets
from loregarden.services.stages.stage_retry_budget import refund_stage_dispatch_charged_before
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from sqlalchemy.orm import defer
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

TERMINAL_HANDOFF_COMMAND_PREFIX = "[terminal-handoff]"

STALE_HANDOFF_NEVER_STARTED_MESSAGE = (
    "Terminal handoff was never started — the copied command did not check in. "
    "Generate a fresh handoff or re-run the stage to continue."
)

STALE_HANDOFF_SHELL_DIED_MESSAGE = (
    "Terminal handoff shell exited without completing the stage. Re-run the stage to continue."
)

HANDOFF_EXITED_MESSAGE = (
    "Terminal handoff CLI session ended without completing the stage. Re-run the stage to continue."
)


def _handoff_checkin_grace_seconds() -> int:
    raw = os.environ.get("LOREGARDEN_HANDOFF_CHECKIN_GRACE_SECONDS", "")
    return int(raw) if raw.isdigit() else 900


def settle_dead_handoff_run(
    session: Session, run: AgentRun, *, message: str, session_ran: bool = True
) -> None:
    """Settle a handoff run whose terminal session is gone.

    Nothing settles a handoff AgentRun while its terminal works — the session
    advances the *workflow* through MCP/UI and the run row just sits RUNNING. So
    the workflow's own state is the only record of what the session achieved:

    - stage still RUNNING → the dead session was the active work; fail the run
      and let the advance mark the stage BLOCKED for a re-run.
    - stage progressed (moved to another key, DONE, or AWAITING a gate) and a
      session actually ran (``session_ran``) → it did its job before ending; the
      run succeeded, and re-touching the workflow here would corrupt real state
      (e.g. re-BLOCK an AWAITING gate). A never-started handoff earns no such
      credit — a human advancing the stage by hand does not make the run a
      success — but the workflow is still left alone.
    - anything else (already BLOCKED, ticket gone) → fail the run, leave the
      workflow alone.
    """
    ticket = session.get(Ticket, run.ticket_id)
    stage_still_running = bool(
        ticket
        and ticket.workflow_stage_key == run.stage_key
        and ticket.workflow_stage_status == StageStatus.RUNNING
    )
    progressed = session_ran and bool(
        ticket
        and (
            ticket.workflow_stage_key != run.stage_key
            or ticket.workflow_stage_status in (StageStatus.DONE, StageStatus.AWAITING)
        )
    )
    OrchestrationService(session).complete_run(
        run,
        status=RunStatus.SUCCEEDED if progressed else RunStatus.FAILED,
        stderr="" if progressed else message,
        advance_workflow=stage_still_running,
    )


def fail_stale_handoff_runs(session: Session, *, ticket_id: str | None = None) -> list[AgentRun]:
    """Reap terminal-handoff runs that are provably dead.

    A handoff run is created RUNNING before any process exists (see
    ``prepare_terminal_handoff``), so an in-flight status alone proves nothing.
    Two conditions are decisive: the command never checked in within the grace
    period (it was never pasted), or it checked in with a shell pid that is no
    longer alive (the terminal died). Anything else is treated as live.
    """
    query = select(AgentRun).where(
        col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        col(AgentRun.command).startswith(TERMINAL_HANDOFF_COMMAND_PREFIX),
    )
    if ticket_id:
        query = query.where(AgentRun.ticket_id == ticket_id)

    now = datetime.now(timezone.utc)
    grace = _handoff_checkin_grace_seconds()
    reaped: list[AgentRun] = []
    for run in session.exec(query).all():
        if run.handoff_accepted_at is None:
            started_at = run.started_at or run.created_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            if (now - started_at).total_seconds() < grace:
                continue
            settle_dead_handoff_run(
                session, run, message=STALE_HANDOFF_NEVER_STARTED_MESSAGE, session_ran=False
            )
        elif run.handoff_pid is not None and not pid_alive(run.handoff_pid):
            settle_dead_handoff_run(session, run, message=STALE_HANDOFF_SHELL_DIED_MESSAGE)
        else:
            continue
        reaped.append(run)
    return reaped


def fail_interrupted_runs(
    session: Session,
    *,
    ticket_id: str | None = None,
    stage_key: str | None = None,
    message: str = INTERRUPTED_RUN_MESSAGE,
) -> list[AgentRun]:
    """Mark orphaned in-flight runs as failed so stages do not stay stuck running.

    Skips triage chat turns. They share the ``triage`` stage_key with the workflow
    stage but are a side channel: routing one through ``complete_run`` would advance
    the workflow off a chat message — blocking the ticket. ``agent_id`` is the
    discriminator (see ``triage_service.triage_run_status``); they are reconciled by
    ``triage_run_service.fail_interrupted_triage_turns`` instead.
    """
    # NOT the per-dispatch settle. `handoff_settle.settle_failed_handoff` closes
    # out ONE run a handoff opened: it fails the run, hands that dispatch charge
    # back, puts that stage back to PENDING, and records a decision saying so.
    # This is the boot/orphan sweep, and it does only the first of those four on
    # purpose. It claims every in-flight run it can see on a ticket, so refunding
    # charges or forcing stages to PENDING here would hand retry budget back
    # across every live stage on a restart, and would record a decision per run
    # for something nobody decided. The orphan shape that *does* record a
    # decision is `settle_orphaned_agent_runs`, below in this module — 976's own
    # description attributed it to this function, which is the mistake a reader
    # holding an editor turns into a budget reset.
    #
    # INVARIANT, load-bearing and easy to break by a locally-correct edit: the
    # ticket-scoped branch below must always select a SUPERSET of what
    # `external_harness._resumable_stage_run` could adopt. That lookup declines on
    # ambiguity — two runs in flight and no fact saying which the harness means —
    # and relies on this reaper to claim what it declined. Narrow this branch (for
    # instance by adding the `external_harness IS NOT NULL` filter the unscoped
    # branch has) and the ambiguous case is stranded RUNNING with nothing that
    # ever settles it.
    #
    # The two are deliberately NOT one shared selector: collapsing them forces a
    # choice between the narrow and broad semantics, or becomes a parameterised
    # query builder hiding the guarantee it exists to preserve. Rejected in
    # lg-workflow-integrity-602; `test_the_reaper_selects_a_superset_of_what_resume_can_adopt`
    # fails if this drifts.
    query = select(AgentRun).where(
        col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        AgentRun.agent_id != TRIAGE_AGENT_ID,
    )
    if ticket_id:
        query = query.where(AgentRun.ticket_id == ticket_id)
    else:
        # Same reasoning as fail_interrupted_orchestration_runs: a stage checked
        # out to an outside harness is not orphaned by this process restarting.
        # A ticket-scoped reap still claims it — that call is a deliberate
        # "start this stage again", which does supersede whoever held it.
        query = query.where(col(AgentRun.external_harness).is_(None))
        # 470. Same side of the same distinction: since 317 detaches the agent,
        # a run sitting at RUNNING during startup may have a live process behind
        # it rather than a dead one. Failing it would be the reaper killing the
        # row of a working agent — strictly worse than the restart it replaced.
        # A ticket-scoped call still claims it, for the reason above.
        survivors = {run.id for run in runs_to_spare(session)}
        if survivors:
            query = query.where(col(AgentRun.id).not_in(survivors))
    if stage_key:
        query = query.where(AgentRun.stage_key == stage_key)

    orch = OrchestrationService(session)
    failed: list[AgentRun] = []
    for run in session.exec(query).all():
        mark_interrupted_usage_if_cli_evidence(session, run)
        if run.external_harness is not None:
            # Reachable, and by the ordinary route: the ticket-scoped branch is
            # what fires when a harness re-checks out a stage it abandoned, and
            # it deliberately does not filter the kind out (the superset
            # invariant above). A bare complete_run defaults to
            # advance_workflow=True and would route a parallel stage off this one
            # member, so the kind settles through the same core its own
            # finish_external_stage uses. renew_lease=False: whoever held this
            # row is being superseded, not vouched for.
            settle_external_run(
                session, run, status=RunStatus.FAILED, stderr=message, renew_lease=False
            )
        else:
            orch.complete_run(run, status=RunStatus.FAILED, stderr=message)
        failed.append(run)
    return failed


STRANDED_NO_REPAIR_REASON = (
    "'{stage_key}' was left running with no run behind it, so nothing judged the work; "
    "the reconcile pass re-runs it automatically while its transient-retry budget "
    "lasts, and leaves it for a person after that."
)


def settle_stranded_stages(
    session: Session,
    *,
    ticket_id: str | None = None,
    message: str = STRANDED_STAGE_MESSAGE,
) -> list[Ticket]:
    """Settle stages left RUNNING with no live run behind them.

    ``fail_interrupted_runs`` reaps by *run*: it selects runs still in flight and
    completes them, which settles their stage on the way through. A stage whose run
    already reached a terminal status without settling it is therefore invisible to
    it — and permanently so, since no later reap will ever select that run again.

    That state is reachable: ``complete_run`` commits the run's terminal status
    before it touches the ticket, so any failure in between leaves exactly this
    residue. It is not cosmetic — a ticket stuck at RUNNING reports itself as an
    active workflow stage, which deadlocks the self-improve restart watcher, so the
    reload that would have recovered it can never fire.

    QUEUED counts as live: a stage legitimately reads RUNNING while its run waits in
    the queue.
    """
    # One reading of "nothing live behind it", shared with the
    # `running_stages_have_a_live_run` invariant: a live run (QUEUED included),
    # a live orchestration (it owns its stage between runs; reading runs alone
    # blocked healthy stages five times on lg-workflow-integrity-802), or an open
    # fan-out. An orchestration that has really died loses its lease and is
    # settled by the step before this one.
    stranded = stranded_running_tickets(session, ticket_ids=[ticket_id] if ticket_id else None)

    orch = OrchestrationService(session)
    settled: list[Ticket] = []
    for ticket in stranded:
        instance, _ = orch.ensure_workflow_instance(ticket, commit=False)
        _, stages = resolve_ticket_stages(session, ticket)
        stage_key = ticket.workflow_stage_key
        if not instance or not stages or not stage_key:
            continue
        try:
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
        except ValueError:
            logger.warning(
                "Stage %s is no longer in ticket %s's template; leaving it unsettled",
                stage_key,
                ticket.external_id,
                exc_info=True,
            )
            continue
        ticket.blocking_issues = record_blocking_issue(
            session,
            ticket,
            run_id=None,
            stage_key=stage_key,
            message=message,
        )
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.SETTLED_STRANDED_STAGE,
            stage_key=stage_key,
            reason=(
                f"Stage '{stage_key}' read RUNNING with no live run behind it; "
                "settled it as blocked so it stops reporting an agent that is not there."
            ),
        )
        # The run behind this stage is already gone, so nothing can spend a
        # repair turn on it. Nothing judged the work either, so the reconcile
        # pass re-runs it (`parked_stage_resume.resume_stranded_stages`); the
        # settlement says so, rather than that it waits for a person (802).
        settle_block(
            session,
            ticket,
            instance=instance,
            stages=stages,
            stage_key=stage_key,
            message=message,
            repairable=False,
            no_repair_reason=STRANDED_NO_REPAIR_REASON.format(stage_key=stage_key),
        )
        session.add(ticket)
        session.add(instance)
        settled.append(ticket)
    if settled:
        session.commit()
        logger.warning(
            "Settled %d stage(s) left running with no live run: %s",
            len(settled),
            ", ".join(t.external_id for t in settled),
        )
    return settled


def fail_interrupted_orchestration_runs(
    session: Session,
    *,
    ticket_id: str | None = None,
    message: str = INTERRUPTED_RUN_MESSAGE,
) -> list[OrchestrationRun]:
    """Mark orphaned orchestration runs as failed.

    An OrchestrationRun left at RUNNING after a server reload/crash makes
    start_orchestration_run() refuse all future runs for its ticket ("Orchestration
    already running"), even though nothing is actually running. fail_interrupted_runs
    already fails the orphaned AgentRun beneath it; this does the same for the parent.
    """
    query = select(OrchestrationRun).where(
        OrchestrationRun.status == OrchestrationRunStatus.RUNNING
    )
    if ticket_id:
        query = query.where(OrchestrationRun.ticket_id == ticket_id)

    # 757. The 470 guard, one level up: an orchestration whose agent process is
    # verifiably alive is not orphaned, whatever this process's own history. The
    # child reaper skips such a run; failing its parent here would have the
    # parent's completion fail that same child as an orphan of a terminal
    # orchestration — the reaper killing a working agent's row by a second route.
    supervising = {
        run.orchestration_run_id for run in runs_to_spare(session) if run.orchestration_run_id
    }
    callbacks = OrchestrationCallbackService(session)
    failed: list[OrchestrationRun] = []
    for run in session.exec(query).all():
        if run.id in supervising:
            logger.warning(
                "Not failing orchestration %s (ticket %s): an agent run beneath it "
                "still has a live process",
                run.run_code,
                run.ticket_id,
            )
            continue
        # An external-harness run has no process here to be orphaned by a
        # reload: it lives in someone's own terminal, which is the reason to use
        # one. Failing it on startup would end the run mid-ticket every time
        # this server restarted, so it is exempt — but only while its lease
        # holds. The exemption used to be unconditional and the cleanup was
        # delegated to an operator surface that does not exist, which is how an
        # abandoned session came to hold a lane permanently rather than until
        # restart. "Not auto-resumed" and "never settled" were being conflated;
        # only the first was ever decided.
        if run.external_harness and not orchestration_lease_expired(session, run):
            continue
        ticket = session.get(Ticket, run.ticket_id)
        if not ticket:
            continue
        callbacks.complete_orchestration(
            run, ticket, status=OrchestrationRunStatus.FAILED, message=message
        )
        failed.append(run)
    return failed


def settle_expired_orchestration_leases(session: Session) -> list[OrchestrationRun]:
    """Make a run whose lease expired terminal, without waiting for a restart.

    The lease alone frees the *slot* — `_occupant_is_live` consults it on every
    status read — but it does not settle the *run*, and only
    `fail_interrupted_orchestration_runs` does that, from the startup lifespan.
    A run left RUNNING with its lane already returned is worse than untidy:
    `claim_orchestration_run` adopts any active run for a ticket, so that ticket
    could not be orchestrated again until a reboot, and `ticket_activity` counts
    a RUNNING orchestration as running, so the ticket kept reporting an agent on
    it — the original symptom, arriving by a second route.

    Runs on the same cadence as the lane reconcile and for the same reason:
    there is no periodic tick in this server, and the board is where a lane busy
    with nothing gets noticed.
    """
    candidates = session.exec(
        select(OrchestrationRun).where(
            col(OrchestrationRun.status).in_(
                [OrchestrationRunStatus.QUEUED, OrchestrationRunStatus.RUNNING]
            )
        )
    ).all()

    callbacks = OrchestrationCallbackService(session)
    settled: list[OrchestrationRun] = []
    for run in candidates:
        # Person-wait is occupancy's reclaim, not this sweep's: the leftover
        # must close SUCCEEDED so resume can start. Settling it FAILED here
        # would win the race whenever the first pass after a 30-minute wait
        # runs this step before `reconcile_lanes`.
        if person_wait_with_terminal_agents(session, run):
            continue
        if not orchestration_lease_expired(session, run):
            continue
        ticket = session.get(Ticket, run.ticket_id)
        if not ticket:
            continue
        # Each run is described by its own subtree, from the same helper the
        # predicate just consulted in this session: the message an operator
        # reads has to be the breadth this sweep actually examined, and one
        # count computed outside the loop would describe the first run's tree
        # for all of them.
        message = expired_lease_message(run.run_code, len(subtree_orchestration_ids(session, run)))
        # The reason is carried in the record itself, not only in the column it
        # is about to be written to: an operator diagnosing a reap greps the
        # server log, and a reason reachable only by querying
        # orchestration_runs.error_message is a reason they never meet.
        logger.warning(
            "Settling orchestration %s (ticket %s): lease expired, last seen %s. %s",
            run.run_code,
            ticket.external_id or ticket.id,
            run.last_seen_at or run.started_at or run.created_at,
            message,
        )
        if ticket.state in OPENABLE_STATES and ends_the_limit(session, run):
            _hold_idle_ticket(callbacks, run, ticket)
        else:
            callbacks.complete_orchestration(
                run, ticket, status=OrchestrationRunStatus.FAILED, message=message
            )
        settled.append(run)
    return settled


def _hold_idle_ticket(
    callbacks: OrchestrationCallbackService, run: OrchestrationRun, ticket: Ticket
) -> None:
    """Block a ticket whose runs keep opening and doing nothing (`idle_orchestrations`).

    The prepared action puts it in the inbox, which also keeps a lane and the
    autopilot from retrying it: the next move is a person's.
    """
    message = idle_hold_message(run)
    logger.warning("Holding ticket %s: %s", ticket.external_id or ticket.id, message)
    callbacks.block_ticket(
        run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld(
            "No agent was running this ticket, so an agent turn has nothing to repair."
        ),
        message=message,
        prepared_action=PreparedAction(
            tier=HumanActionTier.MANUAL,
            attempted=f"{IDLE_RUN_LIMIT} orchestration runs, each left open for its full lease.",
        ),
        declared=BlockKind.HUMAN_ACTION,
    )


AGENT_LEASE_EXPIRED_MESSAGE = (
    "Agent run lease expired: nothing has renewed this run, so the thread that was "
    "supervising it is gone. Failed by the reconciliation sweep rather than by a restart."
)

#: What a reaped EXTERNAL-HARNESS run says instead, as the FIRST LINE of its
#: stderr. An operator meets this sentence in "What stopped it", and it has to
#: carry the whole explanation on its own: no notification, toast or inbox item
#: is written for this reap, because a card in front of a person for a condition
#: the sweep just handled is the inverse of the fix (D5/D6).
#:
#: The two kinds get different sentences deliberately. One message for both
#: would tell an operator reading a reaped *supervised* run that a harness
#: stopped reporting, which is a wrong diagnosis rather than a vague one.
#:
#: "after 2h" is `EXTERNAL_HARNESS_LEASE` written out, and the two change
#: together or this sentence lies.
EXTERNAL_LEASE_LAPSED_MESSAGE = (
    "Harness stopped reporting. Its lease lapsed after 2h with no run-attributed call; "
    "loregarden ended the run and returned the stage to pending. A harness that comes "
    "back is refused as a late completion."
)


def settle_expired_agent_runs(
    session: Session, *, message: str = AGENT_LEASE_EXPIRED_MESSAGE
) -> list[AgentRun]:
    """Fail in-flight runs whose lease says nobody is supervising them.

    The predicate-based counterpart to `fail_interrupted_runs`, and deliberately
    a separate function rather than a flag on it. That one carries restart
    semantics — every in-flight row is an orphan of the process that just died —
    and is correct exactly once, at boot. This one tests each run and is safe to
    call while other runs are genuinely live, which is what lets it run on a
    clock.

    Fails closed on what it cannot resolve: a run whose lease has lapsed but
    whose settlement raises is left for the next pass rather than half-settled.

    Two kinds of run reach this, and they settle through different code because
    settling means different things. A supervised run goes through
    `complete_run` directly — this process owned the thread that died. An
    externally-harnessed run goes through `settle_external_run`, the same core
    its own `finish_external_stage` uses, so a reaped member of a parallel stage
    routes its stage exactly as a hand finish on that member would: one extracted
    function rather than a branch that is a faithful copy today and a divergence
    after the next change to either.

    `renew_lease=False` on that call is the difference between freeing a lane and
    appearing to. Renewing the orchestration lease on behalf of the harness this
    sweep has just judged dead holds the lane for a further ORCHESTRATION_LEASE
    after the act meant to free it.
    """
    candidates = session.exec(
        select(AgentRun).where(col(AgentRun.status).in_(list(IN_PROGRESS_RUN_STATUSES)))
    ).all()

    settled: list[AgentRun] = []
    for run in candidates:
        if not agent_run_lease_expired(session, run):
            continue
        stamp = run.last_seen_at or run.started_at or run.created_at
        logger.warning(
            "Settling agent run %s (ticket %s): lease expired, last seen %s",
            run.run_code,
            run.ticket_id,
            stamp,
        )
        # 625 AC3. The run row is where this gets diagnosed months later, and a
        # bare verdict there cost three wrong diagnoses: the message said which
        # sweep had spoken but not what it judged, so the only way to check it
        # was to reconstruct elapsed time from two timestamps and guess at the
        # lease. Recording the inputs makes the row self-contained — and would
        # have shown immediately whether the run really looked unrenewed.
        mark_interrupted_usage_if_cli_evidence(session, run)
        external = run.external_harness is not None
        stderr = (
            f"{EXTERNAL_LEASE_LAPSED_MESSAGE if external else message}\n"
            f"  last renewed: {stamp}\n"
            f"  lease: {lease_for(run)}\n"
            f"  external_harness: {run.external_harness.value if run.external_harness else 'none'}\n"
            f"  handoff_pid: {run.handoff_pid if run.handoff_pid is not None else 'none'}"
        )
        if external:
            settle_external_run(
                session, run, status=RunStatus.FAILED, stderr=stderr, renew_lease=False
            )
        else:
            OrchestrationService(session).complete_run(run, status=RunStatus.FAILED, stderr=stderr)
        settled.append(run)
    return settled


def settle_orphaned_agent_runs(
    session: Session, *, message: str = ORPHAN_OF_TERMINAL_ORCH_MESSAGE
) -> list[AgentRun]:
    """Fail in-flight agent runs whose parent orchestration is already terminal.

    A different question from ``settle_expired_agent_runs``, and still its own
    sweep now that the lease judges every kind: that one asks whether anything is
    still working, this one needs no answer to that, because the parent is
    already terminal. When it has failed, succeeded, blocked, or cancelled, those
    rows are not work in flight — they are the leftover ``RUNNING`` that made a
    finished ticket look busy on the home board. Its message stays its own, so an
    operator can tell residue of a finished orchestration apart from a harness
    that stopped reporting.
    ``advance_workflow=False``: the orchestration already made the ticket's
    decision; failing residue must not take a second pass at the stage.
    """
    candidates = session.exec(
        select(AgentRun)
        .where(col(AgentRun.status).in_(list(IN_PROGRESS_RUN_STATUSES)))
        .where(col(AgentRun.orchestration_run_id).is_not(None))
    ).all()

    settled: list[AgentRun] = []
    for run in candidates:
        parent = session.get(OrchestrationRun, run.orchestration_run_id)
        if parent is None or parent.status in LIVE_ORCHESTRATION_STATUSES:
            continue
        state = liveness(run.agent_pid, run.agent_pid_identity)
        if state is not ProcessState.GONE:
            # Residue is a row with nothing behind it. A process still working
            # under a parent that went terminal without it (757) is not residue:
            # let it finish, and let its completion say what it found. One `ps`
            # could not answer about is not knowably residue either (862): the
            # next sweep asks again.
            logger.warning(
                "Not settling agent run %s (ticket %s): parent orchestration %s is %s "
                "but pid %s is %s",
                run.run_code,
                run.ticket_id,
                parent.run_code,
                parent.status.value,
                run.agent_pid,
                "still its process" if state is ProcessState.ALIVE else "of unknown state",
            )
            continue
        logger.warning(
            "Settling agent run %s (ticket %s): parent orchestration %s is %s",
            run.run_code,
            run.ticket_id,
            parent.run_code,
            parent.status.value,
        )
        mark_interrupted_usage_if_cli_evidence(session, run)
        OrchestrationService(session).complete_run(
            run, status=RunStatus.FAILED, stderr=message, advance_workflow=False
        )
        # The stage never got to attempt the work, so it must not have paid for
        # one. The budget is charged pre-dispatch and is never reconciled against
        # the outcome, so before this an orphan walked a healthy stage toward its
        # breaker for a reason unrelated to the work — and clearing that breaker
        # costs an operator a deliberate requeue and a reason string
        # (lg-workflow-integrity-697).
        #
        # Once per run by construction: this sweep only selects runs still in
        # flight, and the run is terminal by the line above, so a second pass
        # cannot select it again.
        refunded = 0
        if run.stage_key:
            refunded = refund_stage_dispatch_charged_before(
                session, run.ticket_id, run.stage_key, run.created_at
            )
        ticket = session.get(Ticket, run.ticket_id)
        if ticket is not None:
            record_orchestrator_decision(
                session,
                ticket,
                decision=OrchestratorDecision.SETTLED_ORPHANED_RUN,
                stage_key=run.stage_key or "",
                run_id=run.id,
                reason=(
                    f"Run {run.run_code} was still in flight when its orchestration "
                    f"{parent.run_code} went {parent.status.value}; settled it as failed"
                    + (" and handed its retry attempt back." if refunded else ".")
                ),
                evidence={
                    "run_code": run.run_code,
                    "parent_run_code": parent.run_code,
                    "parent_status": parent.status.value,
                    "attempt_refunded": bool(refunded),
                },
            )
        settled.append(run)
    return settled


def execute_agent_run_background(run_id: str) -> None:
    """Run agent CLI with a fresh DB session."""
    try:
        with Session(engine) as session:
            run_svc = RunService(session)
            run = run_svc.get_run(run_id)
            if not run:
                logger.error("Background run not found: %s", run_id)
                return
            ticket = session.get(Ticket, run.ticket_id)
            if not ticket:
                logger.error("Background run ticket not found: %s", run_id)
                return
            try:
                with supervised(run.id, run_capacity(session, run)):
                    run_svc.executor.execute(run, ticket)
            except RunStoppedBeforeStart as exc:
                logger.warning("Background run %s stopped before start: %s", run_id, exc)
                settle_stopped_before_start(session, run)
    except Exception as exc:
        logger.exception("Background agent run failed: %s", run_id)
        try:
            with Session(engine) as session:
                run = session.get(AgentRun, run_id)
                if run and run.status in IN_PROGRESS_RUN_STATUSES:
                    OrchestrationService(session).complete_run(
                        run,
                        status=RunStatus.FAILED,
                        stderr=str(exc)[:2000] or "Background agent run failed",
                    )
        except Exception:
            logger.exception("Failed to mark run %s as failed after background error", run_id)


def schedule_agent_run(run_id: str) -> None:
    """Queue CLI execution without blocking the API event loop.

    Refuses while draining: starting a turn the process is about to abandon
    wastes an agent invocation and produces a run to interrupt seconds later.
    """
    if is_draining():
        logger.info("Refusing to start run %s: %s", run_id, DRAIN_REFUSED_REASON)
        return
    start_in_background(
        execute_agent_run_background, (run_id,), name=f"loregarden-run-{run_id[:8]}"
    )


class OrchestrationOptions(TypedDict, total=False):
    """How one orchestration runs, as `RunService.orchestrate_ticket` takes it.

    One keyword set for scheduling it and running it in the background, which
    each used to spell out in full; a key left out takes `orchestrate_ticket`'s
    default.
    """

    max_stages: int | None
    driver: OrchestrationDriver | None
    stop_at_stage_key: str | None
    auto_approve: bool
    approve_design_plans: bool
    auto_repair: bool
    timeout_seconds: int | None


def execute_orchestration_background(
    ticket_id: str, **options: Unpack[OrchestrationOptions]
) -> None:
    try:
        with Session(engine) as session:
            ticket = session.get(Ticket, ticket_id)
            if not ticket:
                logger.error("Background orchestration ticket not found: %s", ticket_id)
                return
            RunService(session).orchestrate_ticket(ticket, **options)
    except Exception:  # noqa: BLE001 - background boundary: a dead task must still be reported
        logger.exception("Background orchestration failed for ticket %s", ticket_id)
    finally:
        # This worker is leaving, whatever the run's status: a registry cleared
        # only on success counts the dead ones for the life of the process,
        # which is the leak `detached_snapshot` exists to make visible.
        forget_detached_for_ticket(ticket_id)


def schedule_orchestration(ticket_id: str, **options: Unpack[OrchestrationOptions]) -> None:
    """Queue orchestration without blocking the API event loop.

    Refuses while draining, for the same reason as `schedule_agent_run`.
    """
    if is_draining():
        logger.info("Refusing to orchestrate ticket %s: %s", ticket_id, DRAIN_REFUSED_REASON)
        return
    start_in_background(
        execute_orchestration_background,
        (ticket_id,),
        name=f"loregarden-orch-{ticket_id[:8]}",
        kwargs=dict(options),
        inline_when=InlineSwitch.ORCHESTRATION,
    )


class RunService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.orchestration = OrchestrationService(session)
        self.executor = CliAgentExecutor(session)

    def orchestrate_ticket(
        self,
        ticket: Ticket,
        *,
        driver=None,
        max_stages: int | None = None,
        stop_at_stage_key: str | None = None,
        auto_approve: bool = False,
        approve_design_plans: bool = True,
        auto_repair: bool = True,
        timeout_seconds: int | None = None,
    ) -> OrchestrationRun:
        ws = workspace_for_ticket(self.session, ticket)
        if not ws:
            raise ValueError("Ticket workspace not found")
        profile = resolve_orchestration_profile(ws)
        chosen = driver or profile.unattended_driver

        if chosen == OrchestrationDriver.BUILTIN_AUTOPILOT:
            return BuiltinOrchestrator(self.session).execute(
                ticket,
                profile,
                max_stages=max_stages,
                stop_at_stage_key=stop_at_stage_key,
                auto_approve=auto_approve,
                approve_design_plans=approve_design_plans,
                auto_repair=auto_repair,
                timeout_seconds=timeout_seconds,
            )
        if chosen == OrchestrationDriver.EXTERNAL_MCP:
            return OrchestrationCallbackService(self.session).start_orchestration_run(
                ticket,
                driver=chosen,
                profile_slug=profile.slug,
                auto_approve=auto_approve,
                approve_design_plans=approve_design_plans,
                auto_repair=auto_repair,
                stop_at_stage_key=stop_at_stage_key or "",
                timeout_override_seconds=timeout_seconds,
            )
        raise ValueError("manual_stage driver uses POST /start with manual=true")

    def start_and_execute(
        self, ticket: Ticket, *, stage_key: str | None = None
    ) -> tuple[AgentRun, Ticket]:
        run = self.orchestration.start_run(ticket, stage_key=stage_key)
        self.session.refresh(ticket)
        try:
            with supervised(run.id, run_capacity(self.session, run)):
                completed_run = self.executor.execute(run, ticket)
        except RunStoppedBeforeStart:
            completed_run = settle_stopped_before_start(self.session, run)
        self.session.refresh(ticket)
        return completed_run, ticket

    def start_run_async(
        self,
        ticket: Ticket,
        *,
        stage_key: str | None = None,
        auto_approve: bool = False,
        timeout_seconds: int | None = None,
        force: bool = False,
        dispatch_surface: DispatchSurface = DispatchSurface.HTTP,
    ) -> AgentRun:
        """Create a run and mark the stage running; CLI executes in a background task."""
        target_key = stage_key or ticket.workflow_stage_key
        fail_interrupted_runs(
            self.session,
            ticket_id=ticket.id,
            stage_key=target_key or None,
        )
        run = self.orchestration.start_run(
            ticket,
            stage_key=stage_key,
            auto_approve=auto_approve,
            timeout_override_seconds=timeout_seconds,
            force=force,
            dispatch_surface=dispatch_surface,
        )
        self.session.refresh(ticket)
        return run

    def start_stage_execution(
        self,
        ticket: Ticket,
        *,
        stage_key: str | None = None,
        auto_approve: bool = False,
        timeout_seconds: int | None = None,
        force: bool = False,
        dispatch_surface: DispatchSurface = DispatchSurface.HTTP,
    ) -> AgentRun | None:
        """Start an agent CLI run, or enter a human approval gate for agentless stages.

        ``force`` spends one dispatch past an exhausted stage retry budget — the
        deliberate human re-run the breaker is not meant to stop.
        """
        from loregarden.services.studio_routing import is_agentless_stage

        template = self.orchestration.get_template_for_ticket(ticket)
        if not template:
            raise ValueError("No workflow template for ticket workspace")

        _, stages = self.orchestration._resolve_stages(ticket)
        if not stages:
            raise ValueError("Ticket has no workflow instance")

        target_key = stage_key or ticket.workflow_stage_key
        if not target_key:
            raise ValueError("No stage selected")

        stage_def = next((s for s in stages if s.key == target_key), None)
        if not stage_def:
            raise ValueError(f"Unknown stage key: {target_key}")

        if is_agentless_stage(stage_def):
            if stage_def.key == "done":
                self.orchestration.finalize_workflow(ticket)
                self.session.refresh(ticket)
                return None
            self.orchestration.enter_human_gate(ticket, stage_key=target_key)
            self.session.refresh(ticket)
            return None

        return self.start_run_async(
            ticket,
            stage_key=stage_key,
            auto_approve=auto_approve,
            timeout_seconds=timeout_seconds,
            force=force,
            dispatch_surface=dispatch_surface,
        )

    def list_runs(
        self,
        *,
        ticket_id: str | None = None,
        limit: int = 50,
        include_triage: bool = False,
    ) -> list[AgentRun]:
        query = (
            select(AgentRun)
            .options(defer(AgentRun.stdout), defer(AgentRun.stderr))
            .order_by(AgentRun.created_at.desc())
            .limit(limit)
        )
        if ticket_id:
            query = query.where(AgentRun.ticket_id == ticket_id)
        if not include_triage:
            query = query.where(AgentRun.agent_id != TRIAGE_AGENT_ID)
        return list(self.session.exec(query).all())

    def get_run(self, run_id: str) -> AgentRun | None:
        return self.session.get(AgentRun, run_id)


def _scheduled_orchestration(ticket_id: str, **kwargs) -> None:
    """Adapter installed into the `scheduling` seam.

    A wrapper rather than the function itself, so the name is resolved in this
    module's globals at *call* time. Handing the seam the function object froze
    it at import: patching `run_service.schedule_orchestration` — which the
    approval-resume tests do — rebound the module attribute while the seam went
    on calling the original.
    """
    schedule_orchestration(ticket_id, **kwargs)


# Installed here so lower modules can start a pipeline without importing this
# one, which imports the builtin driver and therefore most of the orchestrator.
set_orchestration_scheduler(_scheduled_orchestration)
