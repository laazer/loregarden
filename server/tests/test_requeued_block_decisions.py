"""A requeue clears the block, so the decision card asking about it closes with it.

lg-carry-product-3304, observed live on 2026-12-13: lg-carry-product-2917 and
lg-carry-product-898 were both requeued at 10:5xZ — `in_progress` at `implement`,
`blocking_issues` empty — and `GET /api/inbox/approvals` still listed a "Decision
needed — …" card for each, asking the operator about a block no longer on either
ticket.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
)
from loregarden.services import invariant_registry, reconciliation
from loregarden.services.block_classification import raise_decision
from loregarden.services.block_settlement import settle_block
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.requeue import requeue_stage
from loregarden.services.requeued_block_decisions import (
    REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD as INVARIANT,
)
from loregarden.services.stale_stage_cards import SUPERSEDED_BY, close_decided_block_cards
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


# ---- break pass (lg-carry-product-3304 test-design): mutants the eight tests
# above survive. Each test below names the smallest wrong implementation it kills.


def test_the_close_reason_names_the_requeued_stage_under_its_own_key(
    db_session, ticket, asking_run
):
    """AC1 asks for the stage *and* the reason, under `response_json.ignored_reason`.

    Kills two mutants `"was requeued" in card.response_json` cannot see: a message
    that drops the interpolated stage ("Closed when a stage was requeued: …"), and
    a writer that stores the reason under any other key, which leaves AC6's reader
    with nothing to read while the substring still matches somewhere in the blob.
    """
    card = _blocked_with_a_decision(db_session, ticket, BRIEF)

    _requeue(db_session, ticket, BRIEF)

    db_session.refresh(card)
    stored = json.loads(card.response_json)
    assert set(stored) == {"ignored_reason"}, f"the reason is not the only key: {sorted(stored)}"
    reason = stored["ignored_reason"]
    assert f"'{BRIEF}'" in reason, f"the close reason does not name the requeued stage: {reason}"
    assert "the call the block named can be made now" in reason


def test_a_requeue_closes_every_pending_decision_on_the_stage_not_just_one(
    db_session, ticket, asking_run
):
    """AC1 says "every pending block_decision card on that ticket for that stage".

    Kills a closer narrowed to `.first()`/`.one()`: every other test here has one
    card per stage, where a first-only closer is indistinguishable from a correct
    one, and the second card stays in the operator's inbox asking about the block
    the first one just stopped asking about.

    `raise_decision` dedupes on (ticket, stage, kind, pending), so the second card
    is written directly — this is the state a dedupe miss leaves, and the one the
    invariant's repair is a backstop for. `.one()` would also *raise* here, which
    is the same defect wearing a traceback.
    """
    first = _blocked_with_a_decision(db_session, ticket, BRIEF)
    second = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.BLOCK_DECISION,
        title="Decision needed — brief (asked twice)",
        stage_key=BRIEF,
        status=ApprovalStatus.PENDING,
    )
    db_session.add(second)
    db_session.commit()

    _requeue(db_session, ticket, BRIEF)

    for card in (first, second):
        db_session.refresh(card)
        assert card.status is ApprovalStatus.IGNORED, f"{card.id} was left pending"
        assert card.resolved_by == SUPERSEDED_BY


def test_the_closer_leaves_a_pending_card_of_another_kind_on_the_same_stage(
    db_session, ticket, asking_run
):
    """AC1 scopes the close to `block_decision`, and only this kind's exemption is
    the one being worked around. Kills a closer that drops the `kind` filter:
    the requeued stage's own gate card would vanish with it, and the stage would
    then run with a human gate nobody answered.
    """
    _blocked_with_a_decision(db_session, ticket, BRIEF)
    gate = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.WORKFLOW_GATE,
        title="Approve Brief completion",
        stage_key=BRIEF,
        status=ApprovalStatus.PENDING,
    )
    db_session.add(gate)
    db_session.commit()

    closed = close_decided_block_cards(
        db_session, ticket, BRIEF, why="Closed when 'brief' was requeued: a reason."
    )

    assert closed == 1
    db_session.refresh(gate)
    assert gate.status is ApprovalStatus.PENDING


def test_the_invariant_is_registered_and_scheduled_under_its_own_name(db_session):
    """AC3's wiring clause, asserted by name.

    `test_invariants.py` checks both directions between `INVARIANTS` and
    `PERIODIC_STEPS`, so dropping this invariant from *both* at once passes every
    generic contract test — the detector then never runs and nothing says so
    (`no_ticket_is_blocked_by_a_live_run_refusal` ran unregistered for a week).
    """
    assert INVARIANT.name == "requeued_blocks_leave_no_decision_card"
    assert INVARIANT.name in {inv.name for inv in invariant_registry.INVARIANTS}
    assert INVARIANT.name in {step.name for step in reconciliation.PERIODIC_STEPS}
    assert INVARIANT.repair is not None, "a report-only invariant repairs nothing"


def test_the_invariant_leaves_a_card_raised_after_the_requeue_that_cleared_a_block(
    db_session, ticket, asking_run
):
    """AC3 says "requeued **after** the card was raised".

    Kills a detector that asks only "was this stage ever requeued": a stage
    blocks, is requeued, blocks again, and the new card is answered by a person —
    not by that earlier requeue. Closing it as superseded would take a decision
    the requeue never took, which is the mirror-image defect
    `superseded_decision_cards` owns.
    """
    _blocked_with_a_decision(db_session, ticket, BRIEF)
    _requeue(db_session, ticket, BRIEF)

    later = _blocked_with_a_decision(db_session, ticket, BRIEF)
    settle_block_cleared_by_hand(db_session, ticket)

    assert later.status is ApprovalStatus.PENDING
    assert [v.subject_id for v in INVARIANT.detect(db_session)] == []


def settle_block_cleared_by_hand(session: Session, ticket: Ticket) -> None:
    """A block lifted by something other than a requeue — an operator, or a repair."""
    ticket.blocking_issues = ""
    ticket.block_kind = None
    ticket.state = TicketState.IN_PROGRESS
    session.add(ticket)
    session.commit()
