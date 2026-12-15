"""A question shows up in its ticket's chat and its initiatives' chats.

On 2026-12-13, 14 questions were asked on tickets init-tinkercg-build-1 covers,
and its thread showed 4 of them, the ones its model chose to draw a card for.
The rest were answered from the inbox hours later.
"""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    QuestionConfidence,
    Ticket,
    TriageMessage,
    WorkItemType,
)
from loregarden.services.initiative_membership import add_member
from loregarden.services.operator_questions import ask_operator
from sqlmodel import Session, col, select
from tests.test_initiative_graph import _initiative
from tests.test_operator_questions import _request
from tests.test_operator_questions import (
    ticket_fixture as _ticket,  # noqa: F401 - registers `ticket`
)


def _thread(db_session: Session, initiative: Ticket, ticket: Ticket) -> BaxterChatSession:
    thread = BaxterChatSession(
        workspace_id=ticket.workspace_id,
        scope=BaxterChatScope.GLOBAL,
        initiative_id=initiative.id,
        title="Drive",
    )
    db_session.add(thread)
    db_session.commit()
    return thread


def _posted(db_session: Session, thread: BaxterChatSession) -> list[BaxterChatMessage]:
    return list(
        db_session.exec(
            select(BaxterChatMessage).where(BaxterChatMessage.session_id == thread.id)
        ).all()
    )


@pytest.fixture(name="member_thread")
def member_thread_fixture(db_session: Session, ticket: Ticket) -> BaxterChatSession:
    initiative = _initiative(db_session)
    add_member(db_session, initiative.id, ticket.id, actor="test")
    return _thread(db_session, initiative, ticket)


def test_a_question_on_a_member_ticket_is_posted_to_the_initiative_chat_once(
    db_session, ticket, member_thread
):
    result = ask_operator(db_session, ticket, _request())
    ask_operator(db_session, ticket, _request())  # the same words again: one card

    [message] = _posted(db_session, member_thread)
    assert message.role == "system"
    assert message.status == "complete"
    text, card = json.loads(message.parts_json)
    assert text == {
        "primitive": "text",
        "content": f"`{ticket.external_id}` asked a question and is going ahead "
        "with its default until you answer.",
    }
    assert card["primitive"] == "operator_question"
    assert card["approval_id"] == result.approval.id
    assert card["ticket_id"] == ticket.id
    assert _request().question in message.content


def test_a_blocking_question_says_its_stage_waits(db_session, ticket, member_thread):
    result = ask_operator(db_session, ticket, _request(confidence=QuestionConfidence.LOW))

    assert result.blocking
    [message] = _posted(db_session, member_thread)
    text, card = json.loads(message.parts_json)
    assert text["content"] == (
        f"`{ticket.external_id}` asked a question, and its stage waits on your answer."
    )
    assert card["approval_id"] == result.approval.id


def test_a_ticket_under_an_initiative_reaches_its_chat_through_the_tree(db_session, ticket):
    initiative = _initiative(db_session)
    milestone = Ticket(
        workspace_id=ticket.workspace_id,
        external_id=f"ms-{initiative.id[:8]}",
        title="M",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    db_session.add(milestone)
    db_session.commit()
    ticket.parent_ticket_id = milestone.id
    db_session.add(ticket)
    db_session.commit()
    thread = _thread(db_session, initiative, ticket)

    result = ask_operator(db_session, ticket, _request())

    [message] = _posted(db_session, thread)
    assert json.loads(message.parts_json)[1]["approval_id"] == result.approval.id


def test_a_ticket_no_initiative_covers_posts_nowhere(db_session, ticket):
    unrelated = _thread(db_session, _initiative(db_session), ticket)

    ask_operator(db_session, ticket, _request())

    assert _posted(db_session, unrelated) == []


def test_an_initiative_with_no_chat_thread_still_files_the_question(db_session, ticket):
    initiative = _initiative(db_session)
    add_member(db_session, initiative.id, ticket.id, actor="test")

    result = ask_operator(db_session, ticket, _request())

    assert result.approval.id
    carded = select(BaxterChatMessage).where(
        col(BaxterChatMessage.parts_json).contains(result.approval.id)
    )
    assert db_session.exec(carded).all() == []


def _ticket_chat(db_session: Session, ticket_id: str) -> list[TriageMessage]:
    return list(
        db_session.exec(select(TriageMessage).where(TriageMessage.ticket_id == ticket_id)).all()
    )


def test_a_question_is_posted_to_its_own_ticket_chat_once(db_session, ticket):
    result = ask_operator(db_session, ticket, _request())
    ask_operator(db_session, ticket, _request())

    [message] = _ticket_chat(db_session, ticket.id)
    assert message.role == "system"
    text, card = json.loads(message.parts_json)
    assert text["primitive"] == "text"
    assert card == {
        "primitive": "operator_question",
        "approval_id": result.approval.id,
        "ticket_id": ticket.id,
        "answer": None,
        "title": None,
    }


def test_a_question_stays_out_of_every_other_tickets_chat(db_session, ticket):
    """Only related approvals: a parent's chat does not collect its children's questions."""
    parent = Ticket(
        external_id=f"parent-{ticket.id[:8]}",
        workspace_id=ticket.workspace_id,
        title="Parent",
        work_item_type=WorkItemType.MILESTONE,
    )
    db_session.add(parent)
    db_session.commit()
    ticket.parent_ticket_id = parent.id
    db_session.add(ticket)
    db_session.commit()

    ask_operator(db_session, ticket, _request())

    assert _ticket_chat(db_session, parent.id) == []
    assert len(_ticket_chat(db_session, ticket.id)) == 1


def test_a_failed_post_is_logged_and_the_question_still_filed(
    db_session, ticket, member_thread, caplog
):
    with (
        patch(
            "loregarden.services.question_chat_posts.post_question_to_chats",
            side_effect=RuntimeError("disk full"),
        ),
        caplog.at_level(logging.ERROR, logger="loregarden.services.question_chat_posts"),
    ):
        result = ask_operator(db_session, ticket, _request())

    assert result.approval.id
    assert _posted(db_session, member_thread) == []
    assert _ticket_chat(db_session, ticket.id) == []
    assert any(
        record.levelno == logging.ERROR and "was not posted to its chats" in record.getMessage()
        for record in caplog.records
    )
