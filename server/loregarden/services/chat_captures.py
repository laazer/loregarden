"""Images a Home chat turn stored to show the operator, filed under the chat session.

A chat turn has no ticket and no agent run, so it cannot attach evidence the way
a stage does (`review_kit`). Its captures live beside the ticket ones, under
``captures_root()/chat/<chat session id>/``, and follow the same rules: sniffed,
size-capped, renamed to a capture id (`review_kit.store_image_file`). ``chat``
cannot be read as a ticket id, so the ticket route never serves these, and a
copy of the captures root for a sandbox carries them along.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from loregarden.services.review_kit import (
    ReviewKitError,
    captures_root,
    is_capture_id,
    is_capture_owner_id,
    store_image_file,
)
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

logger = logging.getLogger(__name__)

CHAT_CAPTURES_SUBDIR = "chat"
REVIEW_SHOTS = "review_shots"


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


def copy_chat_captures(source_session_id: str, target_session_id: str) -> None:
    """Give a fork its own copy, so deleting the original cannot blank its cards."""
    source = chat_captures_dir(source_session_id)
    if not source.is_dir():
        return
    shutil.copytree(source, chat_captures_dir(target_session_id), dirs_exist_ok=True)


class _PartOwner(BaseModel):
    """Just enough of a stored part to see whose image store it names; the rest rides along."""

    model_config = ConfigDict(extra="allow")

    primitive: str = ""
    chat_session_id: str | None = None


_PARTS = TypeAdapter(list[_PartOwner])


def rehome_capture_cards(
    parts_json: str | None, source_session_id: str, target_session_id: str
) -> str | None:
    """A forked message's parts, its image cards pointing at the fork's own copy.

    A card names the session whose store holds its images; copied verbatim, a
    fork's card would read the original's store and break when it is deleted.
    Only cards owned by ``source_session_id`` move; anything else is returned as is.
    """
    if not parts_json or REVIEW_SHOTS not in parts_json:
        return parts_json
    try:
        parts = _PARTS.validate_json(parts_json)
    except ValidationError as exc:
        # The copy still happens, verbatim; only its image cards may read the original's store.
        logger.warning("Forked a message whose parts did not parse; copied as is: %s", exc)
        return parts_json
    owned = [
        part
        for part in parts
        if part.primitive == REVIEW_SHOTS and part.chat_session_id == source_session_id
    ]
    if not owned:
        return parts_json
    for part in owned:
        part.chat_session_id = target_session_id
    return json.dumps([part.model_dump(exclude_unset=True) for part in parts])


def delete_chat_captures(chat_session_id: str) -> None:
    """Remove a deleted thread's images; its cards went with its messages."""
    if not is_capture_owner_id(chat_session_id):
        # Never build a path from an id that could climb out of the store.
        logger.warning("Kept chat captures for %r: not a chat session id", chat_session_id)
        return
    target = chat_captures_dir(chat_session_id)
    if not target.exists():
        return
    try:
        shutil.rmtree(target)
    except OSError:
        # The conversation is already gone; a leftover directory costs disk,
        # not correctness, so the delete stands — but say so.
        logger.exception("Could not remove chat captures at %s", target)
