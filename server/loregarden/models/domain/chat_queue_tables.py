"""The `chat_queued_messages` table: an operator's message waiting for a turn to end."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import ChatSurface, str_enum_column, utcnow
from sqlmodel import Field, SQLModel


class ChatQueuedMessage(SQLModel, table=True):
    """Sent while the thread's turn was running; started when that turn ends.

    One table for every chat surface (`services.chat_queue`), keyed as chat
    waits are (`chat_wait.thread_key`). The row is deleted when its turn starts:
    from then on it is that surface's own user message.
    """

    __tablename__ = "chat_queued_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    surface: ChatSurface = Field(sa_column=str_enum_column(ChatSurface))
    thread_key: str = Field(index=True)
    content: str
    created_at: datetime = Field(default_factory=utcnow)
