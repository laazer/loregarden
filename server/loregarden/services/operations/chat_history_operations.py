"""A Home chat thread's older messages, and the archive it lives in, as operations.

"Load earlier" reads the first; a `/chat/<id>` link reads the second to switch
the chat page to the thread's archive before opening it.

The thread's snapshot carries only its newest page (`baxter_chat_history`);
this serves the page before a message the client already holds. The route
checks the thread belongs to the archive it was asked through before calling.
"""

from __future__ import annotations

from loregarden.models.domain import BaxterChatScope, BaxterChatSession, Workspace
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


class ThreadScopeQuery(BaseModel):
    session_id: str = Field(description="The Home chat thread whose archive to name.")


def _thread_scope(session: Session, args: ThreadScopeQuery, _caller: Caller) -> dict:
    """The chat page's key for the thread's archive (`client/src/lib/chatScope.ts`).

    A workspace thread's key is its workspace's slug; a global one is
    ``@global``, or ``@initiative:<id>`` when it is focused on an initiative.
    """
    chat_session = session.get(BaxterChatSession, args.session_id)
    if chat_session is None:
        raise ChatSessionNotFound(f"No chat session {args.session_id}")
    if chat_session.scope == BaxterChatScope.GLOBAL:
        initiative = chat_session.initiative_id
        return {"scope": f"@initiative:{initiative}" if initiative else "@global"}
    workspace = session.get(Workspace, chat_session.workspace_id)
    if workspace is None:
        raise ChatSessionNotFound(f"Chat session {args.session_id}'s workspace no longer exists")
    return {"scope": workspace.slug}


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
    Operation(
        id=OperationId.CHAT_THREAD_SCOPE,
        effect=Effect.READ,
        args=ThreadScopeQuery,
        handler=_thread_scope,
        unavailable_on={
            Transport.MCP: "it serves the chat page's links; an agent addresses a thread by id",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)

__all__ = ["CHAT_HISTORY_OPERATIONS", "ChatSessionNotFound", "UnknownCursorError"]
