"""Put an agent's question in the chats where the operator is reading.

An operator question lands in the inbox. A question used to reach a chat only
when the model there chose to draw a card for it. Now every question is posted,
as the inbox card itself, to:

* the asking ticket's own chat, and no other ticket's;
* the thread of every initiative that covers the ticket (the one Drive wakes,
  `initiative_drive_wakes.triage_thread`).

Each chat gets a question once, however often the agent asks it again.
"""

from __future__ import annotations

import json
import logging

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    BaxterChatMessage,
    Ticket,
    TriageMessage,
)
from loregarden.models.domain.chat_primitives import OperatorQuestionPart, TextPart
from loregarden.services.chat_primitives import parts_to_jsonable
from loregarden.services.initiative_activity import initiatives_covering
from loregarden.services.initiative_drive_wakes import triage_thread
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _lead(ticket: Ticket, approval: Approval) -> str:
    name = ticket.external_id or ticket.id
    if approval.kind is ApprovalKind.BLOCK_DECISION:
        return f"`{name}` asked a question, and its stage waits on your answer."
    return f"`{name}` asked a question and is going ahead with its default until you answer."


def _card(ticket: Ticket, approval: Approval, lead: str) -> str:
    parts = [
        TextPart(content=lead),
        OperatorQuestionPart(approval_id=approval.id, ticket_id=ticket.id),
    ]
    return json.dumps(parts_to_jsonable(parts))


def _in_thread(session: Session, thread_id: str, approval_id: str) -> bool:
    return (
        session.exec(
            select(BaxterChatMessage.id).where(
                BaxterChatMessage.session_id == thread_id,
                col(BaxterChatMessage.parts_json).contains(approval_id),
            )
        ).first()
        is not None
    )


def _in_ticket_chat(session: Session, ticket_id: str, approval_id: str) -> bool:
    return (
        session.exec(
            select(TriageMessage.id).where(
                TriageMessage.ticket_id == ticket_id,
                col(TriageMessage.parts_json).contains(approval_id),
            )
        ).first()
        is not None
    )


def post_question_to_chats(
    session: Session, ticket: Ticket, approval: Approval, question: str
) -> None:
    """Post ``approval`` to the ticket's chat and each covering initiative's thread, once."""
    lead = _lead(ticket, approval)
    content = f"{lead}\n\n{question}"
    parts_json = _card(ticket, approval, lead)
    if not _in_ticket_chat(session, ticket.id, approval.id):
        session.add(
            TriageMessage(
                ticket_id=ticket.id, role="system", content=content, parts_json=parts_json
            )
        )
    for initiative_id in sorted(initiatives_covering(session, ticket)):
        thread = triage_thread(session, initiative_id)
        if thread is None or _in_thread(session, thread.id, approval.id):
            continue
        session.add(
            BaxterChatMessage(
                session_id=thread.id,
                role="system",
                content=content,
                parts_json=parts_json,
                status="complete",
            )
        )
    session.commit()


def announce_question(session: Session, ticket: Ticket, approval: Approval, question: str) -> None:
    """`post_question_to_chats`, never failing the ask it follows.

    The question is already filed and in the inbox, which is the alternate path;
    a failure to post it is logged, not raised, so the asking agent still gets
    its answer.
    """
    try:
        post_question_to_chats(session, ticket, approval, question)
    except Exception:
        session.rollback()
        logger.exception(
            "Question %s on %s is in the inbox but was not posted to its chats",
            approval.id,
            ticket.external_id or ticket.id,
        )
