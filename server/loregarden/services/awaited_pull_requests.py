"""Check the pull requests parked tickets wait for, and resume a ticket when its PR merges.

A ticket can be stuck on work loregarden does not run: lmkr-proof-three-33's
visual review could not start until a fix on a hand-made lore-eden branch
landed. No ticket stood for that fix, so nothing could be linked, and the
review re-ran into the same wall until the rework cap stopped it.

The CI poll asks once per tick (`ci_poll_scheduler`), not the reconcile sweep:
this is a network read, and the poll is where those are made and where a
failure is reported. What GitHub said is kept on the wait, so the Waiting page
shows it without asking again.

Only a merge ends the wait. A PR closed without merging will never arrive, so
the Waiting page moves it to the person; one that cannot be read keeps
the ticket parked and is reported as an error of the tick.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.wait_tables import (
    AwaitedPullRequestState,
    TicketWait,
    WaitSettlement,
)
from loregarden.services.awaited_pull_request_read import AwaitedReading, read_awaited
from loregarden.services.discovered_work import undecided
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_recovery import (
    InterruptionResume,
    admit_resumes,
    requeue_and_plan_resume,
    schedule_interrupted_resumes,
)
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.requeue import requeue_stage
from loregarden.services.runs.run_concurrency import (
    find_active_orchestration_run,
    find_driving_ancestor,
)
from loregarden.services.tickets.pull_request_ref import PullRequestRef, parse_pull_request_ref
from loregarden.services.tickets.ticket_waits import settle_open_wait
from loregarden.services.wait_wake import WAKE_ACTOR, wake_wait
from loregarden.services.waiting_board import open_waits
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Awaited:
    """One open wait on a pull request, read out of the session before GitHub is asked."""

    wait_id: str
    external_id: str
    ref: PullRequestRef
    since: datetime


@dataclass
class AwaitedPullRequestCheck:
    """One workspace's pass: which tickets were resumed, and what went wrong."""

    released: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _awaited_in(session: Session, workspace: Workspace) -> list[_Awaited]:
    return [
        _Awaited(
            wait.id, ticket.external_id, parse_pull_request_ref(wait.waits_for_pr), wait.created_at
        )
        for wait, ticket in open_waits(session, workspace.id)
        if wait.waits_for_pr
    ]


def check_awaited_pull_requests(
    session: Session, workspace: Workspace, repo_root: Path
) -> AwaitedPullRequestCheck:
    """Ask GitHub about each pull request ``workspace``'s parked tickets wait for."""
    check = AwaitedPullRequestCheck()
    awaited = _awaited_in(session, workspace)
    # No transaction is held while GitHub answers: a read begun before it and
    # written after would be refused as stale by every write made meanwhile.
    session.commit()
    plans: list[tuple[Ticket, InterruptionResume]] = []
    for item in awaited:
        reading = read_awaited(repo_root, item.ref, since=item.since)
        if reading.state is AwaitedPullRequestState.UNREADABLE:
            check.errors.append(
                f"{item.external_id} waits for {item.ref}, which could not be read: "
                f"{reading.detail}"
            )
        try:
            ticket = _record(session, item.wait_id, reading)
            if ticket is None or reading.state is not AwaitedPullRequestState.MERGED:
                continue
            if not _may_release(session, ticket):
                continue
            plan = _release(session, ticket, item, reading)
        except Exception as exc:  # noqa: BLE001 — one wait must not starve the rest; reported below
            session.rollback()
            logger.exception("Checking what %s waits for failed", item.external_id)
            check.errors.append(f"{item.external_id} waits for {item.ref}: {exc}")
            continue
        check.released.append(item.external_id)
        if plan is not None:
            plans.append((ticket, plan))
    requests, _ = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    if check.released:
        logger.warning(
            "Their pull requests merged; released %d ticket(s): %s",
            len(check.released),
            ", ".join(check.released),
        )
    return check


def _record(session: Session, wait_id: str, reading: AwaitedReading) -> Ticket | None:
    """Keep ``reading`` on the wait. Its ticket, or None when the wait ended meanwhile."""
    wait = session.get(TicketWait, wait_id)
    if wait is None or wait.settled_at is not None:
        return None
    ticket = session.get(Ticket, wait.ticket_id)
    if ticket is None or ticket.state is not TicketState.PARKED:
        return None
    wait.pr_state = reading.state
    if reading.state is not AwaitedPullRequestState.UNREADABLE:
        # An unanswered question does not unsay what the last answer named.
        wait.pr_url = reading.url or None
        wait.pr_title = reading.title or None
    wait.pr_detail = reading.detail or None
    wait.pr_checked_at = utcnow()
    session.add(wait)
    session.commit()
    return ticket


def _may_release(session: Session, ticket: Ticket) -> bool:
    """False while loregarden's own drive is still on the ticket.

    That drive stops at its next stage boundary, because the wait holds it
    there; the next pass releases the ticket and resumes it. An external
    harness never stops by itself, so its ticket is handed back to it.
    """
    active = find_active_orchestration_run(session, ticket.id)
    return active is None or active.driver is OrchestrationDriver.EXTERNAL_MCP


def _stage_to_resume(session: Session, ticket: Ticket) -> str:
    """The stage the ticket stopped on, or "" when it never ran or has none left.

    The next runnable stage first: a ticket parked by hand between two stages
    still has its cursor on the one that finished, which must not run again.
    """
    ran = session.exec(select(AgentRun.id).where(AgentRun.ticket_id == ticket.id)).first()
    if ran is None:
        return ""
    orch = OrchestrationService(session)
    following = orch.next_executable_stage_key(ticket)
    if following:
        return following
    cursor = ticket.workflow_stage_key
    if not cursor or orch.stage_status(ticket, cursor) in (None, StageStatus.DONE):
        return ""
    return cursor


def _release(
    session: Session, ticket: Ticket, item: _Awaited, reading: AwaitedReading
) -> InterruptionResume | None:
    """End the wait and carry the ticket on; the plan of the drive to resume, if any."""
    stage_key = _stage_to_resume(session, ticket)
    if not stage_key:
        wake_wait(
            session,
            item.wait_id,
            how=WaitSettlement.REACHED,
            decision=OrchestratorDecision.RELEASED_ON_PULL_REQUEST,
            actor=WAKE_ACTOR,
        )
        return None
    reason = f"The pull request it waited for merged: {reading.url or item.ref}"
    # Settled before the requeue, whose way out of parked would call it cleared.
    settle_open_wait(session, ticket, WaitSettlement.REACHED)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.RELEASED_ON_PULL_REQUEST,
        stage_key=stage_key,
        reason=f"Released {ticket.external_id}: {reason}",
        evidence={"pull_request": str(item.ref), "url": reading.url},
    )
    session.commit()
    if find_active_orchestration_run(session, ticket.id) is not None:
        _requeue(session, ticket, stage_key, reason=reason, state=TicketState.IN_PROGRESS)
        return None
    plan = None
    # An ancestor's live drive starts it in its own child pass, and an undecided
    # finding may not start at all: both only need it back in the backlog.
    if find_driving_ancestor(session, ticket) is None and undecided(session, ticket.id) is None:
        plan = requeue_and_plan_resume(session, ticket, stage_key, reason=reason)
    if ticket.state is TicketState.PARKED:
        # Not resumed above, or its last drive was stopped by a person.
        _requeue(session, ticket, stage_key, reason=reason, state=TicketState.BACKLOG)
    return plan


def _requeue(
    session: Session, ticket: Ticket, stage_key: str, *, reason: str, state: TicketState
) -> None:
    requeue_stage(
        session,
        OrchestrationService(session),
        ticket,
        stage_key=stage_key,
        reason=reason,
        actor="orchestrator",
        state=state,
    )
