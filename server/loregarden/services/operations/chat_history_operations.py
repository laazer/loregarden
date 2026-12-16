"""A Home chat thread's older messages, as an operation: "Load earlier" reads them.

The thread's snapshot carries only its newest page (`baxter_chat_history`);
this serves the page before a message the client already holds. The route
checks the thread belongs to the archive it was asked through before calling.
"""

from __future__ import annotations

from loregarden.models.domain import BaxterChatSession
from loregarden.services.baxter_chat_history import (
    CHAT_MESSAGE_PAGE,
    MAX_CHAT_MESSAGE_PAGE,
    UnknownCursorError,
)
from loregarden.services.baxter_chat_service import chat_message_page
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, Field
from sqlmodel import Session


class ChatSessionNotFound(LookupError):
    """No Home chat thread has this id."""


class EarlierMessagesQuery(BaseModel):
    session_id: str = Field(description="The Home chat thread to page back through.")
    before: str = Field(min_length=1, description="The message the page ends just before.")
    limit: int = Field(
        CHAT_MESSAGE_PAGE,
        ge=1,
        le=MAX_CHAT_MESSAGE_PAGE,
        description="How many settled messages the page holds at most.",
    )


def _earlier_messages(session: Session, args: EarlierMessagesQuery, _caller: Caller) -> dict:
    chat_session = session.get(BaxterChatSession, args.session_id)
    if chat_session is None:
        raise ChatSessionNotFound(f"No chat session {args.session_id}")
    return chat_message_page(session, chat_session, args.before, limit=args.limit)


CHAT_HISTORY_OPERATIONS = (
    Operation(
        id=OperationId.CHAT_MESSAGES_BEFORE,
        effect=Effect.READ,
        args=EarlierMessagesQuery,
        handler=_earlier_messages,
        unavailable_on={
            Transport.MCP: "a chat turn's agent is handed its thread's history in its prompt",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)

__all__ = ["CHAT_HISTORY_OPERATIONS", "ChatSessionNotFound", "UnknownCursorError"]
