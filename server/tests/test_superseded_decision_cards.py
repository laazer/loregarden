"""A decision card raised by a report a requeue had already spent is closed on reconcile.

blob-sprite-studio-194's "Decision 3" (2026-12-08): raised by the asking run's
`blocked` report after the operator's answer requeued `brief`, it cited the
answered question as open and stayed pending for twenty hours. The card is
raised here the way that report raised it (`raise_decision` after the answer);
#1218 stops run completion raising it now, which its own test proves.
"""

from __future__ import annotations

from uuid import uuid4

from loregarden.models.domain import AgentRun, Approval, ApprovalStatus, RunStatus, Ticket
from loregarden.services.block_classification import raise_decision
from loregarden.services.stale_stage_cards import SUPERSEDED_BY
from loregarden.services.superseded_decision_cards import (
    SPENT_REPORTS_RAISE_NO_OPEN_DECISION as INVARIANT,
)
from sqlmodel import Session
from tests.test_answer_outruns_asking_run import (  # noqa: F401 — fixtures used by name
    BRIEF,
    _answer,
    _ask_blocking,
    asking_run_fixture,
    ticket_fixture,
)

REPORT = "Awaiting the required operator confirmation; the question is in the operator inbox."


def _report_decision(session: Session, ticket: Ticket) -> Approval:
    """The decision a `blocked` report raises on `brief`."""
    return raise_decision(session, ticket, stage_key=BRIEF, message=REPORT, options=[])


def _spent_report_decision(session: Session, ticket: Ticket, run: AgentRun) -> Approval:
    """Ask, answer (which requeues `brief`), then the asking run's report raises a decision."""
    _answer(session, _ask_blocking(session, ticket, run))
    return _report_decision(session, ticket)


def _repair(session: Session) -> int:
    assert INVARIANT.repair is not None
    return INVARIANT.repair(session, INVARIANT.detect(session))


def test_a_decision_raised_by_a_spent_report_is_closed(db_session, ticket, asking_run):
    card = _spent_report_decision(db_session, ticket, asking_run)

    assert [v.subject_id for v in INVARIANT.detect(db_session)] == [card.id]
    assert _repair(db_session) == 1

    db_session.refresh(card)
    assert card.status is ApprovalStatus.IGNORED
    assert card.resolved_by == SUPERSEDED_BY
    assert INVARIANT.detect(db_session) == []


def test_a_decision_from_a_live_report_stays_open_when_its_stage_reruns(
    db_session, ticket, asking_run
):
    """lg-code-knowledge-1342's shape: a real decision, then its stage runs again."""
    card = _report_decision(db_session, ticket)
    asking_run.status = RunStatus.SUCCEEDED
    db_session.add(asking_run)
    db_session.add(
        AgentRun(
            run_code=f"r_{uuid4().hex[:8]}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="planner",
            stage_key=BRIEF,
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()

    assert INVARIANT.detect(db_session) == []
    db_session.refresh(card)
    assert card.status is ApprovalStatus.PENDING


def test_repair_rechecks_a_card_answered_since(db_session, ticket, asking_run):
    card = _spent_report_decision(db_session, ticket, asking_run)
    violations = INVARIANT.detect(db_session)
    card.status = ApprovalStatus.APPROVED
    db_session.add(card)
    db_session.commit()

    assert INVARIANT.repair is not None
    assert INVARIANT.repair(db_session, violations) == 0
    db_session.refresh(card)
    assert card.status is ApprovalStatus.APPROVED
