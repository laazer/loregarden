"""Invariant: no pending decision card was raised by a report a requeue had already spent.

A person's answer requeues the stage it was asked on, and a run on that stage
still in flight is spent by it (`requeue.superseded_by_requeue`). Before #1218
its report was still settled, and a `blocked` report raised a decision card on
top of the answer: on blob-sprite-studio-194 (2026-12-08) the operator answered
question 410ab6fc ten seconds after it was asked, and the asking run's report
eleven seconds later raised "Decision 3", citing that question as still open,
with "Park this ticket" as its only option. `brief` then passed and `generate`
ran, and the card stayed pending for twenty hours.

Nothing else closes it. A decision outlives its stage on purpose
(`stale_stage_cards.OUTLIVES_ITS_STAGE`: lg-code-knowledge-1342's real decision
held its gate while ui-design re-ran), so "the stage moved on" is not the test.
The test is the card's own origin: the run whose report raised it started
before a requeue of its stage that came before the card. Such a card restates a
question someone already answered. It also hides the ticket from
`answers_outrank_the_asking_run`, which skips a ticket with an open decision,
so this pass runs before that one.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    InvariantReentry,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.requeue import requeue_artifact_title
from loregarden.services.stale_stage_cards import announce_closed, close_card
from sqlmodel import Session, col, select

_CLOSED_BECAUSE = (
    "Closed by reconcile: raised by the report of run {run}, which a requeue of "
    "'{stage}' had already replaced; the answer that requeued it settled this"
)


def _raising_run(session: Session, approval: Approval) -> AgentRun | None:
    """The newest run on the card's stage that started before the card was raised."""
    return session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == approval.ticket_id)
        .where(AgentRun.stage_key == approval.stage_key)
        .where(col(AgentRun.created_at) < approval.created_at)
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def _superseding_run(session: Session, approval: Approval) -> AgentRun | None:
    """The card's raising run, when a requeue of its stage spent it before the card."""
    run = _raising_run(session, approval)
    if run is None:
        return None
    requeue = session.exec(
        select(Artifact.id)
        .where(Artifact.ticket_id == approval.ticket_id)
        .where(Artifact.kind == ArtifactKind.CONTEXT)
        .where(Artifact.title == requeue_artifact_title(approval.stage_key))
        .where(col(Artifact.created_at) > run.created_at)
        .where(col(Artifact.created_at) <= approval.created_at)
        .limit(1)
    ).first()
    return run if requeue is not None else None


def pending_block_decisions(session: Session) -> Sequence[Approval]:
    """Every pending decision card bound to a ticket and a stage.

    Shared with `requeued_block_decisions`, whose invariant reads the mirror
    image of this one's: both start from the same set of cards.
    """
    return session.exec(
        select(Approval).where(
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
            col(Approval.ticket_id).is_not(None),
            Approval.stage_key != "",
        )
    ).all()


def decisions_raised_by_spent_reports(session: Session) -> list[Violation]:
    """Pending decisions whose raising run a requeue of their stage had replaced."""
    violations: list[Violation] = []
    for approval in pending_block_decisions(session):
        run = _superseding_run(session, approval)
        if run is None:
            continue
        violations.append(
            Violation(
                subject_id=approval.id,
                ticket_id=approval.ticket_id,
                entered_at=approval.created_at,
                detail=(
                    f"decision {approval.id} on '{approval.stage_key}' was raised by run "
                    f"{run.run_code}'s report after a requeue of that stage replaced it"
                ),
            )
        )
    return violations


def close_spent_report_decisions(session: Session, violations: Sequence[Violation]) -> int:
    """Close each card that still qualifies; re-checks each one."""
    closed: list[Approval] = []
    for violation in violations:
        approval = session.get(Approval, violation.subject_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            continue
        run = _superseding_run(session, approval)
        if run is None:
            continue
        close_card(
            session,
            approval,
            _CLOSED_BECAUSE.format(run=run.run_code, stage=approval.stage_key),
        )
        closed.append(approval)
    if closed:
        session.commit()
        for approval in closed:
            announce_closed(session, approval)
    return len(closed)


SPENT_REPORTS_RAISE_NO_OPEN_DECISION = Invariant(
    name="spent_reports_raise_no_open_decision",
    ticket="lg-workflow-integrity-3217",
    statement=(
        "no pending decision card was raised by the report of a run that a requeue of its "
        "stage had replaced before the card was raised"
    ),
    detect=decisions_raised_by_spent_reports,
    repair=close_spent_report_decisions,
    reentry=InvariantReentry.DEFECT,
    # #1218's guard landed 2026-12-08 22:04 UTC; blob-sprite-studio-194's card is backlog.
    since=date(2026, 12, 9),
    prevented_by=(
        "server/tests/test_answer_outruns_asking_run.py"
        "::test_an_answer_during_the_asking_run_outranks_its_blocked_report"
    ),
)
