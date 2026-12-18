"""Images a Home chat turn stored to show the operator, filed under the chat session.

A chat turn has no ticket and no agent run, so it cannot attach evidence the way
a stage does (`review_kit`). Its captures live beside the ticket ones, under
``captures_root()/chat/<chat session id>/``, and follow the same rules: sniffed,
size-capped, renamed to a capture id (`review_kit.store_image_file`). ``chat``
cannot be read as a ticket id, so the ticket route never serves these, and a
copy of the captures root for a sandbox carries them along.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.review_kit import (
    ReviewKitError,
    captures_root,
    is_capture_id,
    is_capture_owner_id,
    store_image_file,
)

CHAT_CAPTURES_SUBDIR = "chat"


def chat_captures_dir(chat_session_id: str) -> Path:
    return captures_root() / CHAT_CAPTURES_SUBDIR / chat_session_id


def store_chat_capture(chat_session_id: str, source: Path) -> str:
    """Copy the image at ``source`` into the session's store; returns its capture id."""
    if not is_capture_owner_id(chat_session_id):
        raise ReviewKitError(f"'{chat_session_id}' is not a chat session id")
    return store_image_file(chat_captures_dir(chat_session_id), source)


def chat_capture_path(chat_session_id: str, capture_id: str) -> Path | None:
    """The stored file, or None when an id is malformed or the file is not in that session's store.

    Both ids are checked by shape before a path is built, and the resolved path
    must still sit inside the session's directory, so a symlink cannot lead out.
    """
    if not is_capture_owner_id(chat_session_id) or not is_capture_id(capture_id):
        return None
    root = chat_captures_dir(chat_session_id).resolve()
    path = (root / capture_id).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path
