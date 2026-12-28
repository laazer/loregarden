"""Invariant: no ticket stays blocked on a question answered while its asker still ran.

Answering a blocking question requeues its stage (`resolve_block_decision`), and
the resume that follows is a no-op while the asking run's orchestration is still
live. On blob-sprite-studio-194 (2026-12-08) the operator answered ten seconds
after the agent asked; the run then finished, its `blocked` report ("question
410ab6fc is in the operator inbox") was settled on top of the requeue, and the
ticket sat blocked on an answered question with nothing open to unblock it.
blob-sprite-studio-190 hit the same order on 2026-12-02.

The guard is `requeue.superseded_by_requeue` in run completion. The repair is
the answer's own: requeue the stage and resume, as the answer path would have
had the run already exited. Kept apart from `requeue` and `run_completion`
because the repair resumes the orchestration (`queued_override_invariant` is
split out for the same reason).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    InvariantReentry,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_resume import resume_orchestration
from loregarden.services.requeue import requeue_stage, requeued_since
from sqlmodel import Session, col, select

_ASKED_KINDS = (ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION)


@dataclass(frozen=True)
class _Stranded:
    ticket: Ticket
    run: AgentRun
    answered: Approval


def _open_questions(session: Session, ticket: Ticket) -> bool:
    return (
        session.exec(
            select(Approval.id)
            .where(Approval.ticket_id == ticket.id)
            .where(Approval.status == ApprovalStatus.PENDING)
            .where(col(Approval.kind).in_(_ASKED_KINDS))
            .limit(1)
        ).first()
        is not None
    )


def _stranded_on(session: Session, ticket: Ticket) -> _Stranded | None:
    """The answer that landed mid-run under this blocked ticket's stage, if any."""
    stage_key = ticket.workflow_stage_key
    if not stage_key or _open_questions(session, ticket):
        return None
    run = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == stage_key)
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    if run is None or run.finished_at is None:
        return None
    answered = session.exec(
        select(Approval)
        .where(Approval.ticket_id == ticket.id, Approval.stage_key == stage_key)
        .where(col(Approval.kind).in_(_ASKED_KINDS))
        .where(Approval.status == ApprovalStatus.APPROVED)
        .where(col(Approval.resolved_at) > run.created_at)
        .where(col(Approval.resolved_at) <= run.finished_at)
        .order_by(col(Approval.resolved_at).desc())
    ).first()
    if answered is None or not requeued_since(session, ticket, stage_key, run.created_at):
        return None
    return _Stranded(ticket=ticket, run=run, answered=answered)


def _all_stranded(session: Session) -> list[_Stranded]:
    blocked = session.exec(select(Ticket).where(Ticket.state == TicketState.BLOCKED)).all()
    return [found for ticket in blocked if (found := _stranded_on(session, ticket)) is not None]


def blocked_on_a_question_answered_mid_run(session: Session) -> list[Violation]:
    """Blocked tickets with no open question, whose stage's last run outlived an answer.

    The block cites a settled question: an approved question on the stage was
    resolved while the stage's newest run was in flight, and requeued the stage
    after that run started. `entered_at` is the run's finish, when its report
    re-blocked the ticket.
    """
    return [
        Violation(
            subject_id=found.ticket.id,
            ticket_id=found.ticket.id,
            entered_at=found.run.finished_at,
            detail=(
                f"{found.ticket.external_id} is blocked on '{found.ticket.workflow_stage_key}' "
                f"though question {found.answered.id} was answered while run "
                f"{found.run.run_code} still ran: {found.ticket.blocking_issues}"
            ),
        )
        for found in _all_stranded(session)
    ]


def requeue_answered_blocks(session: Session, violations: Sequence[Violation]) -> int:
    """Carry out each answer again, re-checked here: requeue the stage and resume."""
    wanted = {violation.subject_id for violation in violations}
    orch = OrchestrationService(session)
    repaired = 0
    for found in _all_stranded(session):
        if found.ticket.id not in wanted:
            continue
        requeue_stage(
            session,
            orch,
            found.ticket,
            stage_key=found.ticket.workflow_stage_key,
            reason=(
                f"Question {found.answered.id} was answered while run {found.run.run_code} "
                "that asked it was still running; its later report re-blocked the stage."
            ),
            actor="workflow",
            state=TicketState.IN_PROGRESS,
        )
        resume_orchestration(session, found.ticket)
        repaired += 1
    return repaired


ANSWERS_OUTRANK_THE_ASKING_RUN = Invariant(
    name="answers_outrank_the_asking_run",
    ticket="blob-sprite-studio-194",
    statement=(
        "no ticket is blocked on a stage with no open question while a question on that "
        "stage was answered, and the stage requeued, during the run whose report blocked it"
    ),
    detect=blocked_on_a_question_answered_mid_run,
    repair=requeue_answered_blocks,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_answer_outruns_asking_run.py"
        "::test_an_answer_during_the_asking_run_outranks_its_blocked_report"
    ),
)
