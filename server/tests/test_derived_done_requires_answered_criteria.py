"""A derived close to done answers for the ticket's criteria (`ticket_state_service.derive`).

`choose` refuses a close with criteria unanswered; `derive` wrote one
whenever a ticket's stages finished. lg-carry-product-3060 reached done that
way after its criteria were rewritten past its gate. Now `derive` holds such a
ticket blocked, says which criteria, and closes it on the first recomputation
after they are settled.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import StageStatus, Ticket, TicketState
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.tickets.ticket_state_service import CRITERIA_HOLD_NOTE, derive
from sqlmodel import Session
from tests.test_criterion_gate import CRITERIA, V3_SHAPE, _met, _orch_run, _set, _ticket_on

_PROOF = "server/tests/test_arms.py::test_reads_width"


def _finish_stages(session: Session, ticket: Ticket) -> None:
    """The gate and the terminal stage done: the stage map now derives `done`."""
    _set(session, ticket, "gate", StageStatus.DONE)
    _set(session, ticket, "done", StageStatus.DONE)


@pytest.fixture(name="before_gate")
def before_gate_fixture(db_session: Session) -> Ticket:
    """Every stage before its gate done, driven since the check, one of two criteria met."""
    ticket = _ticket_on(db_session, V3_SHAPE, through_gate=False)
    _orch_run(db_session, ticket)
    _met(db_session, ticket, CRITERIA[0], _PROOF)
    db_session.commit()
    db_session.refresh(ticket)
    assert ticket.state is not TicketState.DONE, "setup: the gate is still owed"
    return ticket


def test_stages_finishing_with_a_criterion_unanswered_hold_it_blocked_naming_it(
    db_session, before_gate
):
    _finish_stages(db_session, before_gate)

    db_session.refresh(before_gate)
    assert before_gate.state is TicketState.BLOCKED
    assert before_gate.block_kind is BlockKind.WORK
    assert before_gate.blocking_issues.startswith(CRITERIA_HOLD_NOTE)
    assert CRITERIA[1] in before_gate.blocking_issues
    assert CRITERIA[0] not in before_gate.blocking_issues


def test_settling_the_criterion_closes_it_on_the_next_recomputation_and_clears_the_note(
    db_session, before_gate
):
    _finish_stages(db_session, before_gate)
    _met(db_session, before_gate, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    db_session.commit()

    assert derive(before_gate, TicketState.DONE, actor="workflow")
    db_session.commit()

    db_session.refresh(before_gate)
    assert before_gate.state is TicketState.DONE
    assert (before_gate.blocking_issues, before_gate.block_kind) == ("", None)


def test_criteria_rewritten_after_their_proof_hold_it_from_done(db_session, before_gate):
    """lg-carry-product-3060: both met, then one reworded; its proof answers the old words."""
    _met(db_session, before_gate, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    reworded = "Errors name the arm and the reason"
    before_gate.acceptance_criteria_json = serialize_criteria([CRITERIA[0], reworded])
    db_session.add(before_gate)
    db_session.commit()

    _finish_stages(db_session, before_gate)

    db_session.refresh(before_gate)
    assert before_gate.state is TicketState.BLOCKED
    assert reworded in before_gate.blocking_issues


def test_a_block_someone_else_recorded_keeps_its_own_words(db_session, before_gate):
    before_gate.state = TicketState.BLOCKED
    before_gate.block_kind = BlockKind.DECISION
    before_gate.blocking_issues = "Which arm is the default?"
    db_session.add(before_gate)
    db_session.commit()

    derive(before_gate, TicketState.DONE, actor="workflow")

    assert before_gate.state is TicketState.BLOCKED
    assert (before_gate.block_kind, before_gate.blocking_issues) == (
        BlockKind.DECISION,
        "Which arm is the default?",
    )


def test_a_ticket_with_every_criterion_answered_closes_with_no_note(db_session, before_gate):
    _met(db_session, before_gate, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")
    db_session.commit()

    _finish_stages(db_session, before_gate)

    db_session.refresh(before_gate)
    assert before_gate.state is TicketState.DONE
    assert before_gate.blocking_issues == ""
