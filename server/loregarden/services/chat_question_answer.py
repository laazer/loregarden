"""Answering Baxter's question card: only a card that asks, and only once.

Baxter asks the operator with a `qa` card (`models/domain/chat_primitives.QAPart`),
optionally with options to click. The answer is an ordinary user turn in the same
conversation, so the agent continues from it like any other message. A send that
names the card it answers (`answers_question`) is checked here first:

- the message must be an assistant turn in *this* conversation that holds a `qa`
  card, or the answer is refused as a bad request;
- the card must still be open. It is answered by the first user turn after it,
  a message still queued behind a running turn included (`chat_queue`),
  which is the rule the chat card (`laterUserReply`) and the Living Map
  (`living_map/records.py`) already settle on, so a second click, a second tab,
  or a stale page cannot answer the same question twice.
"""

from __future__ import annotations

from loregarden.models.domain import BaxterChatMessage, ChatSurface, TriageMessage
from loregarden.models.domain.chat_primitives import QAPart
from loregarden.services.chat_primitives import parse_primitive_parts
from loregarden.services.chat_queue import queued_since
from sqlmodel import Session, col, select

_QA_PRIMITIVE = QAPart.model_fields["primitive"].default
_USER_ROLE = "user"
_ASSISTANT_ROLE = "assistant"


class QuestionNotAskedError(ValueError):
    """The named message is not a question card in this conversation."""


class QuestionAlreadyAnsweredError(Exception):
    """The question card already has its answer; a second one is refused."""


def _asks(role: str, content: str) -> bool:
    if role != _ASSISTANT_ROLE:
        return False
    return any(part.primitive == _QA_PRIMITIVE for part in parse_primitive_parts(content))


def _refuse_unless_open(
    message_id: str, card: TriageMessage | BaxterChatMessage | None, answered: bool
) -> None:
    if card is None or not _asks(card.role, card.content):
        raise QuestionNotAskedError(
            f"Message {message_id} is not a question in this conversation, so there is "
            "nothing to answer. Reload the chat and answer the card that is showing."
        )
    if answered:
        raise QuestionAlreadyAnsweredError(
            "This question was already answered. Your earlier reply is the one the "
            "agent continued from."
        )


def ensure_triage_question_open(session: Session, ticket_id: str, message_id: str) -> None:
    """Refuse an answer to a ticket triage card that is missing or already answered."""
    card = session.get(TriageMessage, message_id)
    if card is not None and card.ticket_id != ticket_id:
        card = None
    answered = False
    if card is not None:
        reply = session.exec(
            select(TriageMessage.id).where(
                TriageMessage.ticket_id == ticket_id,
                TriageMessage.role == _USER_ROLE,
                col(TriageMessage.created_at) > card.created_at,
            )
        ).first()
        answered = reply is not None or queued_since(
            session, ChatSurface.TICKET_TRIAGE, ticket_id, card.created_at
        )
    _refuse_unless_open(message_id, card, answered)


def ensure_home_question_open(session: Session, chat_session_id: str, message_id: str) -> None:
    """Refuse an answer to a Home Baxter card that is missing or already answered."""
    card = session.get(BaxterChatMessage, message_id)
    if card is not None and card.session_id != chat_session_id:
        card = None
    answered = False
    if card is not None:
        reply = session.exec(
            select(BaxterChatMessage.id).where(
                BaxterChatMessage.session_id == chat_session_id,
                BaxterChatMessage.role == _USER_ROLE,
                col(BaxterChatMessage.created_at) > card.created_at,
            )
        ).first()
        answered = reply is not None or queued_since(
            session, ChatSurface.HOME, chat_session_id, card.created_at
        )
    _refuse_unless_open(message_id, card, answered)
