"""A stage that waits on a pull request elsewhere parks its ticket on it.

The other half of `blocked_kind: tickets`: `waiting_on` may name a pull request
as well as a ticket. A ticket is linked as a prerequisite (`dependency_hold`);
a pull request has no ticket to link, so the ticket is parked on it, and
`awaited_pull_requests` resumes it when that merges.
"""

from __future__ import annotations

from loregarden.models.domain import (
    BlockKind,
    OrchestratorDecision,
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.wait_tables import ParkWait, TicketWait, WaitKind, WaitSettlement
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.tickets.pull_request_ref import (
    PullRequestRef,
    PullRequestRefError,
    names_pull_request,
    parse_pull_request_ref,
)
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_waits import open_wait, replace_wait
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, col, select

PARK_ACTOR = "agent"

_REASON_CHARS = 300


def reported_pull_requests(report: StageReport | None) -> list[str]:
    """The pull requests a `blocked` report says its ticket waits on, as written."""
    if (
        report is None
        or report.status != StageReportStatus.BLOCKED
        or report.blocked_kind is not BlockKind.TICKETS
    ):
        return []
    return [ref for ref in report.waiting_on if names_pull_request(ref)]


def _already_waited_out(session: Session, ticket: Ticket) -> list[PullRequestRef]:
    """Every pull request this ticket already waited for until it merged."""
    waits = session.exec(
        select(TicketWait).where(
            TicketWait.ticket_id == ticket.id,
            TicketWait.settled_how == WaitSettlement.REACHED,
            col(TicketWait.waits_for_pr).is_not(None),
        )
    ).all()
    named = [text for wait in waits for text in (wait.waits_for_pr, wait.pr_url) if text]
    return [parse_pull_request_ref(text) for text in named]


def _reason(report: StageReport, ref: PullRequestRef, others: list[PullRequestRef]) -> str:
    said = " ".join(report.reroute_context.split())
    if len(said) > _REASON_CHARS:
        said = f"{said[:_REASON_CHARS].rstrip()}…"
    text = said or f"Waits for {ref} to merge"
    if others:
        text += f" (also named: {', '.join(str(other) for other in others)})"
    return text


def park_on_reported_pull_requests(
    session: Session, ticket: Ticket, report: StageReport, *, stage_key: str
) -> str:
    """Park ``ticket`` on the first pull request ``report`` names. Why not, or "" when it did.

    One at a time, because a ticket has one open wait: the stage runs again when
    it merges, and names the next if that is still in the way.

    One already waited for is refused. The stage re-ran after it merged and
    asked for it again, so waiting is not what is wrong, and parking would
    release the ticket straight back into the same report.
    """
    refs: list[PullRequestRef] = []
    problems: list[str] = []
    for text in reported_pull_requests(report):
        try:
            refs.append(parse_pull_request_ref(text))
        except PullRequestRefError as exc:
            problems.append(str(exc))
    if problems:
        return "; ".join(problems)
    past = _already_waited_out(session, ticket)
    pending = [ref for ref in refs if not any(ref.names_same(done) for done in past)]
    if not pending:
        named = ", ".join(str(ref) for ref in refs)
        return (
            f"{named} already merged while this ticket waited for it, and the stage is still stuck"
        )
    ref, *others = pending
    wait = ParkWait(
        kind=WaitKind.EXTERNAL, reason=_reason(report, ref, others), waits_for_pr=str(ref)
    )
    ticket.blocking_issues = ""
    ticket.block_kind = None
    instance = workflow_instance_for(session, ticket.id)
    if instance is not None:
        _, stages = resolve_ticket_stages(session, ticket, instance=instance)
        set_stage_status(ticket, instance, stages, stage_key, StageStatus.PENDING)
        session.add(instance)
    if ticket.state is TicketState.PARKED:
        # A person parked it while the stage ran: their wait stands.
        if open_wait(session, ticket.id) is None:
            replace_wait(session, ticket, wait, actor=PARK_ACTOR)
    else:
        choose(session, ticket, TicketState.PARKED, actor=PARK_ACTOR, wait=wait)
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.PARKED_ON_PULL_REQUEST,
            stage_key=stage_key,
            reason=f"Parked {ticket.external_id} until {ref} merges: {wait.reason}",
            evidence={"pull_request": str(ref)},
        )
    session.add(ticket)
    session.commit()
    return ""
