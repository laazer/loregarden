"""A Home chat thread is read a page at a time: newest page in the snapshot, older by cursor."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import BaxterChatMessage, utcnow
from loregarden.services.baxter_chat_history import CHAT_MESSAGE_PAGE
from sqlmodel import Session

BASE = "/api/workspaces/loregarden/baxter-chat/sessions"


@pytest.fixture(name="long_thread")
def long_thread_fixture(client: TestClient, db_session: Session) -> tuple[str, list[str]]:
    """A thread of CHAT_MESSAGE_PAGE + 7 settled messages, plus one pending row.

    The last two settled rows share a timestamp, so the `(created_at, id)` order
    is what keeps a cursor from skipping or repeating one of them.
    """
    res = client.post(BASE, json={})
    assert res.status_code == 201
    session_id = res.json()["id"]
    start = utcnow() - timedelta(hours=1)
    count = CHAT_MESSAGE_PAGE + 7
    rows = [
        BaxterChatMessage(
            session_id=session_id,
            role="user" if i % 2 == 0 else "assistant",
            content=f"message {i}",
            created_at=start + timedelta(seconds=min(i, count - 2)),
        )
        for i in range(count)
    ]
    rows.append(
        BaxterChatMessage(
            session_id=session_id,
            role="assistant",
            status="pending",
            created_at=start + timedelta(seconds=count + 1),
        )
    )
    db_session.add_all(rows)
    db_session.commit()
    ordered = sorted(rows[:-1], key=lambda m: (m.created_at, m.id))
    return session_id, [m.id for m in ordered]


def test_the_snapshot_carries_only_the_newest_page_and_counts_the_rest(
    client: TestClient, long_thread: tuple[str, list[str]]
):
    session_id, ids = long_thread
    snapshot = client.get(f"{BASE}/{session_id}").json()

    assert [m["id"] for m in snapshot["messages"]] == ids[-CHAT_MESSAGE_PAGE:]
    assert snapshot["earlier_count"] == len(ids) - CHAT_MESSAGE_PAGE


def test_paging_back_from_the_snapshot_reaches_the_first_message_once_each(
    client: TestClient, long_thread: tuple[str, list[str]]
):
    session_id, ids = long_thread
    snapshot = client.get(f"{BASE}/{session_id}").json()
    seen = [m["id"] for m in snapshot["messages"]]
    earlier = snapshot["earlier_count"]
    while earlier:
        page = client.get(
            f"{BASE}/{session_id}/messages", params={"before": seen[0], "limit": 3}
        ).json()
        assert page["messages"], "a page with earlier_count > 0 must hold a message"
        seen = [m["id"] for m in page["messages"]] + seen
        earlier = page["earlier_count"]
        assert earlier == len(ids) - len(seen)

    assert seen == ids


def test_a_short_thread_has_nothing_earlier(client: TestClient):
    session_id = client.post(BASE, json={}).json()["id"]
    snapshot = client.get(f"{BASE}/{session_id}").json()

    assert snapshot["messages"] == []
    assert snapshot["earlier_count"] == 0


def test_a_cursor_from_another_thread_is_refused_not_answered_empty(
    client: TestClient, long_thread: tuple[str, list[str]]
):
    _, ids = long_thread
    other = client.post(BASE, json={}).json()["id"]

    res = client.get(f"{BASE}/{other}/messages", params={"before": ids[-1]})

    assert res.status_code == 404


def test_a_page_larger_than_the_cap_is_refused(
    client: TestClient, long_thread: tuple[str, list[str]]
):
    session_id, ids = long_thread
    res = client.get(f"{BASE}/{session_id}/messages", params={"before": ids[-1], "limit": 10_000})

    assert res.status_code == 422


def test_a_workspace_thread_is_not_paged_through_the_global_archive(
    client: TestClient, long_thread: tuple[str, list[str]]
):
    session_id, ids = long_thread
    res = client.get(
        f"/api/baxter-chat/global/sessions/{session_id}/messages", params={"before": ids[-1]}
    )

    assert res.status_code == 404
