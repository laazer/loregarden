"""A requeue clears the block, so the decision card asking about it closes with it.

lg-carry-product-3304, observed live on 2026-12-13: lg-carry-product-2917 and
lg-carry-product-898 were both requeued at 10:5xZ — `in_progress` at `implement`,
`blocking_issues` empty — and `GET /api/inbox/approvals` still listed a "Decision
needed — …" card for each, asking the operator about a block no longer on either
ticket.
"""

from __future__ import annotations

from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    BlockKind,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
)
from loregarden.services.block_classification import raise_decision
from loregarden.services.block_settlement import settle_block
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.requeue import requeue_stage
from loregarden.services.requeued_block_decisions import (
    REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD as INVARIANT,
)
from loregarden.services.stale_stage_cards import SUPERSEDED_BY
from sqlmodel import Session, select
from tests.test_answer_outruns_asking_run import (  # noqa: F401 — fixtures used by name
    BRIEF,
    GENERATE,
    asking_run_fixture,
    ticket_fixture,
)

MESSAGE = "The code work is complete; only the visual lane has no record shape it can write."
OPTIONS = ["Declare a terminal instance template", "Waive the visual lane for this ticket"]


def _blocked_with_a_decision(session: Session, ticket: Ticket, stage_key: str) -> Approval:
    """The state a `blocked` report leaves: the block on the ticket, the card in the inbox."""
    OrchestrationService(session).update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            stage_key=stage_key,
            stage_status=StageStatus.BLOCKED,
            state=TicketState.BLOCKED,
        ),
    )
    ticket.blocking_issues = MESSAGE
    session.add(ticket)
    session.commit()
    # The real path: the classifier stamps the kind, records CLASSIFIED_BLOCK,
    # and raises the card. Nothing else proves the card is about a block.
    settle_block(
        session,
        ticket,
        stage_key=stage_key,
        message=MESSAGE,
        declared=BlockKind.DECISION,
        options=OPTIONS,
        repairable=False,
        no_repair_reason="No agent turn can pick between these; only a person can.",
    )
    card = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).one()
    return card


def _requeue(session: Session, ticket: Ticket, stage_key: str) -> None:
    requeue_stage(
        session,
        OrchestrationService(session),
        ticket,
        stage_key=stage_key,
        reason="The dispatch sanction shipped; the call the block named can be made now.",
        actor="mcp",
        state=TicketState.IN_PROGRESS,
    )


def _repair(session: Session) -> int:
    assert INVARIANT.repair is not None
    return INVARIANT.repair(session, INVARIANT.detect(session))


def test_a_requeue_closes_the_decision_card_for_the_block_it_cleared(
    db_session, ticket, asking_run
):
    card = _blocked_with_a_decision(db_session, ticket, BRIEF)

    _requeue(db_session, ticket, BRIEF)

    db_session.refresh(card)
    assert card.status is ApprovalStatus.IGNORED
    assert card.resolved_by == SUPERSEDED_BY
    assert "was requeued" in card.response_json
    assert "the call the block named can be made now" in card.response_json
    db_session.refresh(ticket)
    assert ticket.blocking_issues == ""


def test_a_decision_on_another_stage_is_untouched_by_the_requeue(db_session, ticket, asking_run):
    """The requeue answers its own stage's block, not a decision filed elsewhere."""
    elsewhere = raise_decision(
        db_session, ticket, stage_key=GENERATE, message=MESSAGE, options=OPTIONS
    )
    _blocked_with_a_decision(db_session, ticket, BRIEF)

    _requeue(db_session, ticket, BRIEF)

    db_session.refresh(elsewhere)
    assert elsewhere.status is ApprovalStatus.PENDING


def test_a_decision_holding_a_later_gate_survives_a_requeue_of_no_block(
    db_session, ticket, asking_run
):
    """lg-code-knowledge-1342's case: a live decision, and a requeue that cleared no block."""
    card = raise_decision(db_session, ticket, stage_key=BRIEF, message=MESSAGE, options=OPTIONS)
    assert not ticket.blocking_issues and ticket.block_kind is None

    _requeue(db_session, ticket, BRIEF)

    db_session.refresh(card)
    assert card.status is ApprovalStatus.PENDING
    assert INVARIANT.detect(db_session) == []


def test_the_invariant_closes_a_card_a_requeue_left_pending(db_session, ticket, asking_run):
    """The rows already in the state when the guard shipped: reopened to stand for them."""
    card = _blocked_with_a_decision(db_session, ticket, BRIEF)
    _requeue(db_session, ticket, BRIEF)
    card.status = ApprovalStatus.PENDING
    card.resolved_by = ""
    db_session.add(card)
    db_session.commit()

    assert [v.subject_id for v in INVARIANT.detect(db_session)] == [card.id]
    assert _repair(db_session) == 1

    db_session.refresh(card)
    assert card.status is ApprovalStatus.IGNORED
    assert card.resolved_by == SUPERSEDED_BY
    assert INVARIANT.detect(db_session) == []


def test_the_invariant_leaves_a_card_whose_ticket_is_still_blocked(db_session, ticket, asking_run):
    card = _blocked_with_a_decision(db_session, ticket, BRIEF)
    _requeue(db_session, ticket, BRIEF)
    card.status = ApprovalStatus.PENDING
    db_session.add(card)
    ticket.blocking_issues = MESSAGE
    ticket.block_kind = BlockKind.DECISION
    db_session.add(ticket)
    db_session.commit()

    assert INVARIANT.detect(db_session) == []


def test_repair_rechecks_a_card_answered_since(db_session, ticket, asking_run):
    card = _blocked_with_a_decision(db_session, ticket, BRIEF)
    _requeue(db_session, ticket, BRIEF)
    card.status = ApprovalStatus.PENDING
    db_session.add(card)
    db_session.commit()
    violations = INVARIANT.detect(db_session)
    card.status = ApprovalStatus.APPROVED
    db_session.add(card)
    db_session.commit()

    assert INVARIANT.repair is not None
    assert INVARIANT.repair(db_session, violations) == 0
    db_session.refresh(card)
    assert card.status is ApprovalStatus.APPROVED
