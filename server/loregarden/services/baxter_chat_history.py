"""A Home chat thread's settled messages, newest page first.

A long thread is read a page at a time: the snapshot the client polls carries
only the newest ``CHAT_MESSAGE_PAGE`` messages, and the client asks for older
ones (``chat_messages_before``) when the operator scrolls back to them. Every
page states how many settled messages are still older than it, so the client
knows whether to offer "Load earlier" without a second request.

Messages are ordered by ``(created_at, id)``: two rows written in the same
instant still have one order, so a cursor never skips or repeats a row.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import BaxterChatMessage
from loregarden.services.chat_attachments import load_attachments_json
from loregarden.services.chat_primitives import load_parts_json
from sqlalchemy import ColumnElement, and_, func
from sqlmodel import Session, col, or_, select

# Enough to fill a tall window several times over and to hold the turn in
# flight with its context; small enough that a 1.5s poll of a long thread stays
# cheap. Older history is one "Load earlier" away.
CHAT_MESSAGE_PAGE = 50
# A client may ask for bigger pages, but not for the whole archive in one go.
MAX_CHAT_MESSAGE_PAGE = 200


@dataclass(frozen=True)
class MessagePage:
    """Settled messages in thread order, and how many settled ones precede them."""

    messages: list[BaxterChatMessage]
    earlier_count: int


class UnknownCursorError(LookupError):
    """The ``before`` cursor names no settled message of this thread."""


def chat_message_view(message: BaxterChatMessage, wake: dict | None = None) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "parts": load_parts_json(message.parts_json),
        # "" on every turn sent without a `/skill`, which is most of them.
        "skill_name": message.skill_name,
        "attachments": [
            a.model_dump(mode="json") for a in load_attachments_json(message.attachments_json)
        ],
        "created_at": message.created_at.isoformat(),
        # The Drive wake this reply answers; the thread draws it as an activity row.
        "wake": wake,
    }


def _settled(session_id: str) -> ColumnElement[bool]:
    # A pending assistant row has no content yet; run status reports it instead.
    return and_(
        col(BaxterChatMessage.session_id) == session_id,
        col(BaxterChatMessage.status) != "pending",
    )


def _before(anchor: BaxterChatMessage) -> ColumnElement[bool]:
    return or_(
        col(BaxterChatMessage.created_at) < anchor.created_at,
        and_(
            col(BaxterChatMessage.created_at) == anchor.created_at,
            col(BaxterChatMessage.id) < anchor.id,
        ),
    )


def _page(
    session: Session, session_id: str, limit: int, before: ColumnElement[bool] | None = None
) -> MessagePage:
    where = _settled(session_id) if before is None else and_(_settled(session_id), before)
    newest_first = list(
        session.exec(
            select(BaxterChatMessage)
            .where(where)
            .order_by(col(BaxterChatMessage.created_at).desc(), col(BaxterChatMessage.id).desc())
            .limit(limit)
        ).all()
    )
    total = session.exec(select(func.count()).select_from(BaxterChatMessage).where(where)).one()
    return MessagePage(messages=newest_first[::-1], earlier_count=int(total) - len(newest_first))


def latest_chat_messages(
    session: Session, session_id: str, *, limit: int = CHAT_MESSAGE_PAGE
) -> MessagePage:
    """The newest ``limit`` settled messages of a thread, oldest of them first."""
    return _page(session, session_id, limit)


def chat_messages_before(
    session: Session, session_id: str, before_id: str, *, limit: int = CHAT_MESSAGE_PAGE
) -> MessagePage:
    """The ``limit`` settled messages just older than ``before_id``.

    Raises ``UnknownCursorError`` when ``before_id`` is not a settled message of
    this thread: an answer of "nothing earlier" would tell the client it has
    reached the start of a thread it has not.
    """
    anchor = session.get(BaxterChatMessage, before_id)
    if anchor is None or anchor.session_id != session_id or anchor.status == "pending":
        raise UnknownCursorError(f"No message {before_id!r} in this chat session")
    return _page(session, session_id, limit, _before(anchor))
