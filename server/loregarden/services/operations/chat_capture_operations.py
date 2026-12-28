"""A Home chat turn's images, as operations: the agent stores one, the page reads it.

``chat_capture_store`` is how a turn with no ticket and no run shows the
operator a picture: it copies a file the turn captured into the thread's store
(`services.chat_captures`) and answers the capture id with a ready
``review_shots`` card. ``chat_capture`` serves that file to the chat page,
from that thread's store only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loregarden.models.domain import BaxterChatSession
from loregarden.services.chat_captures import chat_capture_path, store_chat_capture
from loregarden.services.operations.chat_history_operations import ChatSessionNotFound
from loregarden.services.operations.review_operations import CaptureNotFound
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class ChatCaptureIn(BaseModel):
    """The thread, and the image file to show in it."""

    model_config = ConfigDict(extra="forbid")

    chat_session_id: str = Field(
        min_length=1,
        description="This thread's chat session id, as the turn prompt gives it.",
    )
    path: str = Field(
        min_length=1,
        description="Absolute path of a PNG, JPEG, GIF or WebP file on this machine.",
    )
    caption: str = Field("", description="What the picture shows, under it in the card.")


class ChatCaptureRef(BaseModel):
    chat_session_id: str
    capture_id: str


def _store(session: Session, args: ChatCaptureIn, _caller: Caller) -> dict[str, Any]:
    chat_session_id = args.chat_session_id.strip()
    if session.get(BaxterChatSession, chat_session_id) is None:
        raise ChatSessionNotFound(f"No chat session {chat_session_id}")
    capture_id = store_chat_capture(chat_session_id, Path(args.path).expanduser())
    shot = {"capture_id": capture_id, "caption": args.caption}
    return {
        "capture_id": capture_id,
        # Emitted as-is in a fenced `loregarden` block, it shows the picture.
        "card": {"primitive": "review_shots", "chat_session_id": chat_session_id, "shots": [shot]},
    }


def _capture(_session: Session, ref: ChatCaptureRef, _caller: Caller) -> Path:
    path = chat_capture_path(ref.chat_session_id, ref.capture_id)
    if path is None:
        raise CaptureNotFound(
            f"No capture {ref.capture_id} stored for chat session {ref.chat_session_id}"
        )
    return path


CHAT_CAPTURE_OPERATIONS = (
    Operation(
        id=OperationId.CHAT_CAPTURE_STORE,
        effect=Effect.WRITE,
        args=ChatCaptureIn,
        handler=_store,
        unavailable_on={
            Transport.REST: "the agent stores what it captured from inside its turn; the "
            "operator attaches their own images with the composer's attachments",
        },
    ),
    Operation(
        id=OperationId.CHAT_CAPTURE,
        effect=Effect.READ,
        args=ChatCaptureRef,
        handler=_capture,
        unavailable_on={
            Transport.MCP: "the agent already has the file it stored; this serves the page",
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)
