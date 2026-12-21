"""A chosen close to done answers for the ticket's criteria (`ticket_state_service.choose`).

`done_tickets_have_settled_criteria` re-entered from closes that skipped the
check the workflow, rollup and aggregator make: `update_ticket` (four in
December) and the merge queue's close (one). The check now sits in the one
writer of a chosen state: an unanswered close is refused, and a close that
delivered the work elsewhere records each criterion it leaves as waived.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from loregarden.models.domain import Ticket, TicketState, UpdateTicketRequest
from loregarden.models.domain.criterion_tables import CriterionDisposition
from loregarden.services.criterion_ledger import settlements_of
from loregarden.services.merge_queue_landed_tickets import _close
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tickets.ticket_state_service import CriteriaUnanswered, choose
from loregarden.services.unsettled_criteria_runs import done_tickets_with_unsettled_criteria
from sqlmodel import Session
from tests.test_criterion_gate import CRITERIA, V3_SHAPE, _met, _orch_run, _ticket_on


@pytest.fixture(name="half_answered")
def half_answered_fixture(db_session: Session) -> Ticket:
    """In progress, driven since the check, one of its two criteria met."""
    ticket = _ticket_on(db_session, V3_SHAPE, through_gate=False)
    _orch_run(db_session, ticket)
    _met(db_session, ticket, CRITERIA[0], "server/tests/test_arms.py::test_reads_width")
    ticket.state = TicketState.IN_PROGRESS
    db_session.add(ticket)
    db_session.commit()
    assert done_tickets_with_unsettled_criteria(db_session) == [], "setup: open, so not reported"
    return ticket


def _reported_once_done(session: Session, ticket: Ticket) -> list[str]:
    session.refresh(ticket)
    return [v.ticket_id for v in done_tickets_with_unsettled_criteria(session)]


def test_a_close_with_a_criterion_unanswered_is_refused_naming_it(db_session, half_answered):
    with pytest.raises(CriteriaUnanswered, match="Errors name the arm") as refused:
        choose(db_session, half_answered, TicketState.DONE, actor="agent")

    assert refused.value.criteria == [CRITERIA[1]]
    assert half_answered.state is TicketState.IN_PROGRESS
    assert CRITERIA[1] not in settlements_of(db_session, half_answered)


def test_an_update_ticket_close_is_refused_and_writes_nothing(db_session, half_answered):
    """The path four of December's re-entries took: the edit an agent or the page sends."""
    with pytest.raises(CriteriaUnanswered):
        OrchestrationService(db_session).update_ticket_manual(
            half_answered, UpdateTicketRequest(state=TicketState.DONE)
        )
    db_session.rollback()

    db_session.refresh(half_answered)
    assert half_answered.state is TicketState.IN_PROGRESS


def test_a_close_delivered_elsewhere_waives_what_it_leaves_and_says_where(
    db_session, half_answered
):
    choose(
        db_session,
        half_answered,
        TicketState.DONE,
        actor="merge_queue",
        delivered_elsewhere="PR #9 landed as abc123",
    )
    db_session.commit()

    waived = settlements_of(db_session, half_answered)[CRITERIA[1]]
    assert waived.disposition is CriterionDisposition.WAIVED
    assert (waived.settled_by, waived.reason) == ("merge_queue", "PR #9 landed as abc123")
    assert settlements_of(db_session, half_answered)[CRITERIA[0]].disposition is (
        CriterionDisposition.MET
    ), "a criterion already answered keeps its answer"
    assert _reported_once_done(db_session, half_answered) == []


def test_the_merge_queues_close_waives_naming_its_pr(db_session, half_answered):
    """lg-durable-remote-3003: the queue closed a ticket its PR's `Ticket:` line named."""
    entry = SimpleNamespace(pr_number=1529, pr_url="https://example.invalid/pr/1529")
    _close(db_session, half_answered, entry, "0123456789abcdef")

    assert half_answered.state is TicketState.DONE
    waived = settlements_of(db_session, half_answered)[CRITERIA[1]]
    assert waived.reason == "PR #1529 landed as 0123456789ab"
    assert _reported_once_done(db_session, half_answered) == []


def test_the_operators_close_at_the_missing_input_question_waives(db_session, half_answered):
    OrchestrationService(db_session).update_ticket_manual(
        half_answered,
        UpdateTicketRequest(state=TicketState.DONE),
        delivered_elsewhere="the operator closed it as done",
    )
    db_session.commit()

    assert half_answered.state is TicketState.DONE
    assert _reported_once_done(db_session, half_answered) == []


def test_a_fully_answered_close_records_no_waiver(db_session, half_answered):
    _met(db_session, half_answered, CRITERIA[1], "server/tests/test_arms.py::test_names_the_arm")

    choose(db_session, half_answered, TicketState.DONE, actor="agent", delivered_elsewhere="PR #1")

    assert {s.disposition for s in settlements_of(db_session, half_answered).values()} == {
        CriterionDisposition.MET
    }
