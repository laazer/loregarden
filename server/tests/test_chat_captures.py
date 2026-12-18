"""A Home chat turn shows the operator an image it captured, with no ticket and no run.

`loregarden_attach_chat_image` stores the file under the chat session
(`services.chat_captures`); the chat page reads it back from that session's
store only, and a `review_shots` card naming the session renders it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.tool_ids import (
    AUTO_APPROVED_MCP_TOOLS,
    ORCHESTRATED_DENIED_MCP_TOOLS,
    McpTool,
)
from loregarden.models.domain.chat_primitives import ReviewShotsPart
from loregarden.services.chat_captures import chat_capture_path, chat_captures_dir
from loregarden.services.operations import Caller, OperationId, Transport, run_operation
from loregarden.services.review_kit import MAX_CAPTURE_BYTES, ReviewKitError
from pydantic import ValidationError
from sqlmodel import Session

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
WORKSPACE_CHAT = "/api/workspaces/loregarden/baxter-chat/sessions"


@pytest.fixture
def chat_id(client: TestClient) -> str:
    return client.post(WORKSPACE_CHAT, json={}).json()["id"]


@pytest.fixture
def other_chat_id(client: TestClient) -> str:
    return client.post(WORKSPACE_CHAT, json={}).json()["id"]


@pytest.fixture
def screenshot(tmp_path: Path) -> Path:
    path = tmp_path / "home-proof.png"
    path.write_bytes(PNG)
    return path


def _attach(session: Session, chat_session_id: str, path: Path, caption: str = "") -> dict:
    return run_operation(
        session,
        OperationId.CHAT_CAPTURE_STORE,
        {"chat_session_id": chat_session_id, "path": str(path), "caption": caption},
        Caller(transport=Transport.MCP),
    )


def _capture_url(chat_session_id: str, capture_id: str) -> str:
    return f"/api/baxter-chat/threads/{chat_session_id}/captures/{capture_id}"


def test_one_call_naming_the_chat_stores_the_image_and_answers_a_ready_card(
    db_session: Session, chat_id: str, screenshot: Path
):
    answer = _attach(db_session, chat_id, screenshot, caption="Needs you on the right")

    capture_id = answer["capture_id"]
    assert capture_id.endswith(".png") and capture_id != screenshot.name
    assert (chat_captures_dir(chat_id) / capture_id).read_bytes() == PNG
    card = ReviewShotsPart.model_validate(answer["card"])
    assert (card.chat_session_id, card.ticket_id) == (chat_id, None)
    assert [(s.capture_id, s.caption) for s in card.shots] == [
        (capture_id, "Needs you on the right")
    ]


def test_the_tool_is_auto_approved_for_chat_and_denied_to_a_stage():
    assert McpTool.ATTACH_CHAT_IMAGE in AUTO_APPROVED_MCP_TOOLS
    assert McpTool.ATTACH_CHAT_IMAGE in ORCHESTRATED_DENIED_MCP_TOOLS


@pytest.mark.parametrize(
    ("content", "refusal"),
    [
        (b"not an image at all", "is not a PNG, JPEG, GIF or WebP image"),
        (b"", "bytes; it must be 1.."),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * MAX_CAPTURE_BYTES, "bytes; it must be 1.."),
    ],
)
def test_review_kits_rules_refuse_what_is_not_a_small_image(
    db_session: Session, chat_id: str, tmp_path: Path, content: bytes, refusal: str
):
    path = tmp_path / "shot.png"
    path.write_bytes(content)
    with pytest.raises(ReviewKitError, match=refusal):
        _attach(db_session, chat_id, path)
    assert not chat_captures_dir(chat_id).exists() or not any(chat_captures_dir(chat_id).iterdir())


def test_a_missing_file_or_an_unknown_chat_is_refused(
    db_session: Session, chat_id: str, screenshot: Path, tmp_path: Path
):
    with pytest.raises(ReviewKitError, match="does not exist"):
        _attach(db_session, chat_id, tmp_path / "nope.png")
    with pytest.raises(LookupError, match="No chat session"):
        _attach(db_session, "0f0f0f0f-0000-0000-0000-000000000000", screenshot)


def test_a_capture_is_served_for_its_chat_and_refused_for_another(
    client: TestClient, db_session: Session, chat_id: str, other_chat_id: str, screenshot: Path
):
    capture_id = _attach(db_session, chat_id, screenshot)["capture_id"]

    served = client.get(_capture_url(chat_id, capture_id))
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    assert served.content == PNG

    assert client.get(_capture_url(other_chat_id, capture_id)).status_code == 404
    assert client.get(f"/api/baxter-chat/threads//captures/{capture_id}").status_code == 404
    # The ticket route never reaches the chat store.
    assert client.get(f"/api/review/captures/chat/{capture_id}").status_code == 404


@pytest.mark.parametrize(
    ("session_part", "capture_part"),
    [
        ("..", "{capture}"),
        ("..%2F..", "{capture}"),
        ("{chat}", "..%2F..%2Fetc%2Fpasswd"),
        ("{chat}", "..%2F{other}%2F{capture}"),
        ("{chat}", "a" * 32 + ".exe"),
    ],
)
def test_traversal_through_either_id_is_refused(
    client: TestClient,
    db_session: Session,
    chat_id: str,
    other_chat_id: str,
    screenshot: Path,
    session_part: str,
    capture_part: str,
):
    capture_id = _attach(db_session, other_chat_id, screenshot)["capture_id"]
    values = {"chat": chat_id, "other": other_chat_id, "capture": capture_id}
    url = _capture_url(session_part.format(**values), capture_part.format(**values))
    assert client.get(url).status_code == 404


def test_a_symlink_out_of_the_store_is_not_served(chat_id: str, tmp_path: Path):
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    store = chat_captures_dir(chat_id)
    store.mkdir(parents=True)
    link = store / ("b" * 32 + ".png")
    link.symlink_to(outside)
    assert chat_capture_path(chat_id, link.name) is None


@pytest.mark.parametrize(
    "owners",
    [
        {},
        {"ticket_id": "1ea947ed-5a75", "chat_session_id": "2fb947ed-5a75"},
        {"chat_session_id": "../x"},
    ],
)
def test_a_card_names_exactly_one_valid_owner(owners: dict):
    shot = {"capture_id": "a" * 32 + ".png", "caption": ""}
    with pytest.raises(ValidationError):
        ReviewShotsPart.model_validate({"primitive": "review_shots", "shots": [shot], **owners})


def test_a_session_id_that_walks_into_another_sessions_store_is_refused(
    db_session: Session, chat_id: str, other_chat_id: str, screenshot: Path
):
    capture_id = _attach(db_session, other_chat_id, screenshot)["capture_id"]
    # Resolves inside the other session's directory, so containment alone would serve it.
    assert chat_capture_path(f"{chat_id}/../{other_chat_id}", capture_id) is None
    assert chat_capture_path(other_chat_id, capture_id) is not None
