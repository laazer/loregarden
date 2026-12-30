"""After an amend, the settling stage settles only the new criteria (lg-loregarden-rework-3401).

An amend reopens implement and all after it, and settlements stay keyed by criterion
text, so the criteria settled before it are still settled. The verifier was told
to settle every criterion anyway: after the last amend on the 34 tickets amended
in the 30 days to 2026-12-16 (45 new criteria), 322 of 418 settlements were
rewritten. Its first turn after an amend is now told which criteria are open.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from loregarden.agents.stage_context import turn_context_lines
from loregarden.models.domain import AgentRun, RunStatus, StageStatus, Ticket, utcnow
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.amend_brief import amend_brief
from loregarden.services.criterion_ledger import unsettled
from loregarden.services.spec_snapshot import stamp_run_spec
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session
from tests.test_criterion_gate import CRITERIA, V3_SHAPE, _met, _ticket_on
from tests.test_scope_round import _decide, _file

WITH_TEST_DESIGN = [
    V3_SHAPE[0],
    {"key": "test-design", "name": "Tests", "agent_id": "test_designer", "order": 2},
    *({**stage, "order": stage["order"] + 1} for stage in V3_SHAPE[1:]),
]

NEW = "The width is logged once per arm"


def _run(session: Session, ticket: Ticket, stage_key: str, *, minutes_ago: int) -> AgentRun:
    run = AgentRun(
        run_code=f"run_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="verifier" if stage_key == "verify" else "architecture_reviewer",
        stage_key=stage_key,
        status=RunStatus.SUCCEEDED,
        created_at=utcnow() - timedelta(minutes=minutes_ago),
    )
    session.add(run)
    session.commit()
    return run


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """A ticket whose verify passed with both criteria settled, about to enter its gate."""
    ticket = _ticket_on(db_session, V3_SHAPE, through_gate=False)
    for criterion in CRITERIA:
        _met(db_session, ticket, criterion, "server/tests/test_arms.py::test_reads_width")
    _run(db_session, ticket, "verify", minutes_ago=30)
    return ticket


def _amend(session: Session, ticket: Ticket) -> None:
    reviewer = _run(session, ticket, "review", minutes_ago=10)
    finding = _file(session, reviewer, "Width is never logged", parent=ticket)
    _decide(session, None, finding, "amend", criterion=NEW)
    session.refresh(ticket)


def test_an_amend_leaves_the_earlier_settlements_standing_and_reopens_verify(db_session, ticket):
    """The control: the data is already right; only the brief was not."""
    _amend(db_session, ticket)

    assert load_criteria(ticket.acceptance_criteria_json)[-1] == NEW
    assert unsettled(db_session, ticket) == [NEW]
    _, stages = resolve_ticket_stages(db_session, ticket)
    stage_map = parse_stage_map(workflow_instance_for(db_session, ticket.id), stages)
    assert stage_map["verify"] is StageStatus.PENDING


def test_verify_after_an_amend_is_told_to_settle_only_the_new_criterion(db_session, ticket):
    _amend(db_session, ticket)
    verify = _run(db_session, ticket, "verify", minutes_ago=0)

    text = "\n".join(turn_context_lines(db_session, ticket, verify, None))

    assert "## Why you're here — the scope was amended" in text
    assert f"- {NEW}" in text
    for criterion in CRITERIA:
        assert f"- {criterion}" not in text
    assert "The other 2 criteria stay settled" in text


def test_with_every_criterion_settled_since_the_brief_says_so(db_session, ticket):
    _amend(db_session, ticket)
    _met(db_session, ticket, NEW, "server/tests/test_arms.py::test_reads_width")

    brief = amend_brief(db_session, ticket, "verify", before=utcnow())

    assert "Every criterion is already settled" in brief
    assert "The other 3 criteria stay settled" in brief


def test_no_amend_since_the_last_pass_means_no_brief(db_session, ticket):
    assert amend_brief(db_session, ticket, "verify", before=utcnow()) == ""


def test_an_amend_before_the_last_pass_is_already_answered(db_session, ticket):
    _amend(db_session, ticket)
    _run(db_session, ticket, "verify", minutes_ago=0)

    assert amend_brief(db_session, ticket, "verify", before=utcnow() + timedelta(minutes=1)) == ""


def test_a_first_verify_settles_everything_as_before(db_session):
    ticket = _ticket_on(db_session, V3_SHAPE, through_gate=False)
    _amend(db_session, ticket)

    assert amend_brief(db_session, ticket, "verify", before=utcnow()) == ""


def test_only_the_settling_stage_gets_the_brief(db_session, ticket):
    _amend(db_session, ticket)
    assert amend_brief(db_session, ticket, "review", before=utcnow()) == ""


@pytest.fixture(name="designed")
def designed_fixture(db_session: Session) -> Ticket:
    """A ticket whose tests were designed for the criteria it had then."""
    ticket = _ticket_on(db_session, WITH_TEST_DESIGN, through_gate=False)
    run = _run(db_session, ticket, "test-design", minutes_ago=30)
    stamp_run_spec(db_session, run, ticket)
    return ticket


def test_implement_after_an_amend_is_told_to_write_the_new_criterions_test(db_session, designed):
    _amend(db_session, designed)
    implement = _run(db_session, designed, "implement", minutes_ago=0)

    text = "\n".join(turn_context_lines(db_session, designed, implement, None))

    assert "## Why you're here — the scope was amended" in text
    assert f"- {NEW}" in text
    assert "write its test before the code" in text
    for criterion in CRITERIA:
        assert f"- {criterion}" not in text


def test_implement_is_told_nothing_when_the_tests_were_designed_after_the_amend(
    db_session, designed
):
    _amend(db_session, designed)
    again = _run(db_session, designed, "test-design", minutes_ago=0)
    stamp_run_spec(db_session, again, designed)

    later = utcnow() + timedelta(minutes=1)
    assert amend_brief(db_session, designed, "implement", before=later) == ""


def test_implement_is_told_nothing_without_an_amend(db_session, designed):
    assert amend_brief(db_session, designed, "implement", before=utcnow()) == ""


def test_implement_is_told_nothing_in_a_workflow_that_designs_no_tests(db_session):
    undesigned = _ticket_on(db_session, V3_SHAPE, through_gate=False)
    _amend(db_session, undesigned)
    assert amend_brief(db_session, undesigned, "implement", before=utcnow()) == ""
