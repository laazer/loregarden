"""An agent answers an inbox item for the operator, with their words kept on it.

blob-sprite-studio-190: the operator told the ticket chat to reject canonical
v0015 because the sleeves should be short, and the chat could only stage a card
for them to press. The relay answers it, provided the words are theirs.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Approval, ApprovalStatus, Ticket, TriageMessage
from loregarden.models.domain.enums import utcnow
from loregarden.services.approval_views import approval_history
from loregarden.services.operator_questions import ask_operator, settled_answer
from loregarden.services.operator_relay import (
    OperatorWordsNotFound,
    RelayRequest,
    relay_operator_answer,
)
from loregarden.services.operator_relay_record import (
    RESOLVED_BY_RELAY,
    WordsSource,
    relay_record,
)
from sqlmodel import Session
from tests.test_operator_questions import (  # noqa: F401 - ticket_fixture is the fixture
    OPTIONS,
    QUESTION,
    _request,
    ticket_fixture,
)

SAID = "Reject it — the sleeves should be short, nothing else"
WORDS = "the sleeves should be short"


def _ask(session: Session, ticket: Ticket) -> Approval:
    return ask_operator(session, ticket, _request()).approval


def _said(session: Session, ticket: Ticket, content: str, *, minutes_ago: int = 0) -> TriageMessage:
    message = TriageMessage(
        ticket_id=ticket.id,
        role="user",
        content=content,
        created_at=utcnow() - timedelta(minutes=minutes_ago),
    )
    session.add(message)
    session.commit()
    return message


def _relay(session: Session, asked: Approval, **overrides) -> Approval:
    fields = {
        "approval_id": asked.id,
        "approve": True,
        "operator_words": WORDS,
        "source": WordsSource.LOREGARDEN_CHAT,
        "relayed_by": "Baxter",
        "answers": {QUESTION: OPTIONS[1]},
        "response_text": WORDS,
    }
    fields.update(overrides)
    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        return relay_operator_answer(session, RelayRequest(**fields))


def test_words_the_operator_wrote_answer_the_question_and_stay_on_it(db_session, ticket):
    asked = _ask(db_session, ticket)
    message = _said(db_session, ticket, SAID)

    resolved = _relay(db_session, asked)

    assert resolved.status is ApprovalStatus.APPROVED
    assert resolved.resolved_by == RESOLVED_BY_RELAY
    record = relay_record(resolved)
    assert record is not None
    assert (record.operator_words, record.message_id, record.relayed_by) == (
        WORDS,
        message.id,
        "Baxter",
    )
    outcome, answer = settled_answer(resolved)
    assert outcome == "overridden" and OPTIONS[1] in answer
    [item] = [row for row in approval_history(db_session, [ticket.id]) if row.id == asked.id]
    assert item.relay == record


def test_a_relaying_agents_note_is_its_own_and_never_labelled_the_operators(db_session, ticket):
    asked = _ask(db_session, ticket)
    _said(db_session, ticket, SAID)
    note = "Regenerate from the revised criteria; keep the approved drafts"

    resolved = _relay(db_session, asked, response_text=note)

    _, answer = settled_answer(resolved)
    assert answer == (
        f"{OPTIONS[1]}\nIn the operator's words: {WORDS}\nNote from Baxter, who relayed it: {note}"
    )


def test_words_no_operator_wrote_are_refused_and_the_item_stays_open(db_session, ticket):
    asked = _ask(db_session, ticket)
    _said(db_session, ticket, "looks fine to me")

    with pytest.raises(OperatorWordsNotFound):
        _relay(db_session, asked)

    db_session.refresh(asked)
    assert asked.status is ApprovalStatus.PENDING


def test_words_said_before_the_question_was_raised_do_not_answer_it(db_session, ticket):
    _said(db_session, ticket, SAID, minutes_ago=30)
    asked = _ask(db_session, ticket)

    with pytest.raises(OperatorWordsNotFound):
        _relay(db_session, asked)


def test_words_said_outside_loregarden_are_kept_as_given(db_session, ticket):
    asked = _ask(db_session, ticket)

    resolved = _relay(db_session, asked, source=WordsSource.OUTSIDE_LOREGARDEN, approve=False)

    assert resolved.status is ApprovalStatus.REJECTED
    record = relay_record(resolved)
    assert record is not None
    assert (record.source, record.message_id) == (WordsSource.OUTSIDE_LOREGARDEN, "")


def test_an_answer_with_no_words_is_refused(db_session, ticket):
    asked = _ask(db_session, ticket)

    with pytest.raises(ValueError, match="operator_words is required"):
        _relay(db_session, asked, operator_words="  ")


def test_over_mcp_a_chat_agent_relays_and_a_pipeline_stage_cannot(db_session, ticket):
    asked = _ask(db_session, ticket)
    _said(db_session, ticket, SAID)
    arguments = {
        "approval_id": asked.id,
        "approve": True,
        "operator_words": WORDS,
        "answers": {QUESTION: OPTIONS[1]},
        "relayed_by": "Baxter",
    }

    with pytest.raises(ValueError, match="not available to orchestrated pipeline agents"):
        execute_tool(db_session, McpTool.RELAY_OPERATOR_ANSWER, arguments, orchestrated=True)
    db_session.refresh(asked)
    assert asked.status is ApprovalStatus.PENDING

    with patch("loregarden.services.runs.run_service.schedule_orchestration"):
        reply = json.loads(execute_tool(db_session, McpTool.RELAY_OPERATOR_ANSWER, arguments))

    assert reply["status"] == ApprovalStatus.APPROVED.value
    assert reply["operator_words"] == WORDS
