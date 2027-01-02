"""The websocket that replaced the queue dashboard's polling."""

import asyncio
import inspect
import logging
import threading
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest
from loregarden.api import parallel, queue_events, queue_management
from loregarden.api.queue_events import REFRESH_INTERVAL_SECONDS, _send_snapshot, _snapshot
from loregarden.services.event_hub import event_hub
from loregarden.websocket_events import QUEUE_TOPIC, emit_time_limit_extended
from starlette.websockets import WebSocketDisconnect


@pytest.fixture(name="ws_client")
def ws_client_fixture(client, isolated_db):
    """The queue socket opens its own sessions, so it needs the test engine.

    A session held for the life of the socket would cache its first read and
    every later snapshot would repeat it — so the handler deliberately does not
    take the `get_session` dependency the rest of the API uses, and the engine
    is the seam instead.
    """
    with patch("loregarden.api.queue_events.engine", isolated_db):
        yield client


def test_connecting_delivers_a_snapshot_without_being_asked(ws_client):
    """First paint must not wait for a state change; an idle queue still has to
    render, and it renders from this."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        message = socket.receive_json()

    assert message["type"] == "queue_status"
    assert set(message["data"]) == {
        "active_runs",
        "queued_runs",
        # Each slot with what runs in it and what waits behind it.
        "lanes",
        "available_slots",
        "total_slots",
        "queue_length",
        "estimated_clear_seconds",
        # Projected wait before the last queued entry starts — forward-looking,
        # unlike stats.longest_wait_seconds.
        "estimated_wait_seconds",
        # Waiters that hold no lane, so they cannot be expressed as a lane card.
        "waiting_for_capacity",
        "stats",
    }


def test_an_idle_queue_reports_no_clear_estimate(ws_client):
    """With no completed runs there is nothing to estimate from, and the
    dashboard must be told that rather than handed a made-up number."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        snapshot = socket.receive_json()["data"]

    assert snapshot["estimated_clear_seconds"] is None


def test_the_snapshot_matches_the_rest_endpoint(ws_client):
    """A client that falls back to polling must not see a different shape."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        pushed = socket.receive_json()["data"]

    polled = ws_client.get("/api/parallel/status").json()

    assert pushed == polled


def test_an_event_pushes_a_fresh_snapshot_promptly(ws_client):
    """The point of the socket. Arriving inside the refresh interval is what
    distinguishes 'the event woke us' from 'the periodic tick fired anyway' —
    without this margin the test would pass on a socket that ignores events
    entirely."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot

        started = time.monotonic()
        event_hub.publish(QUEUE_TOPIC, {"type": "execution_update"})
        message = socket.receive_json()
        elapsed = time.monotonic() - started

    assert message["type"] == "queue_status"
    assert elapsed < REFRESH_INTERVAL_SECONDS / 2


def test_a_notifiable_event_is_forwarded_alongside_the_snapshot(ws_client):
    """The snapshot says what the queue looks like now; it cannot say that a run
    just finished. Toasts need the event itself, so both go out."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot

        event_hub.publish(
            QUEUE_TOPIC,
            {"type": "run_completed", "data": {"runId": "run-1", "status": "succeeded"}},
        )
        forwarded = socket.receive_json()
        snapshot = socket.receive_json()

    assert forwarded["type"] == "queue_event"
    assert forwarded["data"]["type"] == "run_completed"
    assert forwarded["data"]["data"]["runId"] == "run-1"
    assert snapshot["type"] == "queue_status"


def test_execution_update_produces_a_snapshot_but_no_toast(ws_client):
    """'The queue changed' is what the snapshot already conveys. Forwarding it
    too would fire a toast on every reorder."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot

        event_hub.publish(QUEUE_TOPIC, {"type": "execution_update"})
        message = socket.receive_json()

    assert message["type"] == "queue_status"


def test_a_burst_coalesces_to_one_snapshot_and_one_toast_per_run(ws_client):
    """A completion promotes the next run, which updates the queue. That is one
    thing happening, so it must not stack duplicate toasts or snapshots."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot

        for _ in range(3):
            event_hub.publish(
                QUEUE_TOPIC,
                {"type": "queue_promoted", "data": {"runId": "run-1", "slotNumber": 1}},
            )
        event_hub.publish(QUEUE_TOPIC, {"type": "execution_update"})

        started = time.monotonic()
        messages = []
        # Everything the burst produces arrives well inside the periodic tick;
        # whatever has not arrived by then is not part of the burst.
        while time.monotonic() - started < REFRESH_INTERVAL_SECONDS / 2:
            messages.append(socket.receive_json())
            if len(messages) >= 2:
                break

    assert [m["type"] for m in messages] == ["queue_event", "queue_status"]
    assert messages[0]["data"]["data"]["runId"] == "run-1"


def test_an_event_for_another_workspace_does_not_wake_this_socket(ws_client):
    """Every workspace's queue changes constantly; a dashboard must not be
    pushed to for a workspace nobody is looking at."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot

        started = time.monotonic()
        event_hub.publish("workspace:ws-2", {"type": "execution_update"})
        socket.receive_json()
        elapsed = time.monotonic() - started

    # The next snapshot came from the periodic tick, not from the ws-2 event.
    assert elapsed >= REFRESH_INTERVAL_SECONDS / 2


def test_the_socket_enforces_the_api_token(ws_client):
    """TokenAuthMiddleware extends BaseHTTPMiddleware and never sees a
    websocket scope, so the handler must check for itself."""
    with patch("loregarden.core.auth.settings") as cfg:
        cfg.api_token = "s3cret"
        with pytest.raises(WebSocketDisconnect):
            with ws_client.websocket_connect("/ws/queue?token=wrong") as socket:
                socket.receive_json()


def test_a_valid_token_is_accepted(ws_client):
    with patch("loregarden.core.auth.settings") as cfg:
        cfg.api_token = "s3cret"
        with ws_client.websocket_connect("/ws/queue?token=s3cret") as socket:
            assert socket.receive_json()["type"] == "queue_status"


def test_disconnecting_releases_the_subscription(ws_client):
    """Otherwise every closed tab leaves a queue the hub keeps filling."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()
        assert event_hub.subscriber_count(QUEUE_TOPIC) == 1

    deadline = time.monotonic() + 5
    while event_hub.subscriber_count(QUEUE_TOPIC) and time.monotonic() < deadline:
        time.sleep(0.05)

    assert event_hub.subscriber_count(QUEUE_TOPIC) == 0


class _RecordingSocket:
    """Just enough websocket to see what a failed snapshot sends."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_a_failed_snapshot_is_reported_rather_than_drawn_as_an_empty_queue():
    """The failure this exists for: a missing `queued_runs` table used to reach
    the board as a healthy, empty queue."""
    socket = _RecordingSocket()

    with patch(
        "loregarden.api.queue_events._snapshot",
        AsyncMock(side_effect=RuntimeError("no such table: queued_runs")),
    ):
        healthy = await _send_snapshot(socket)

    assert healthy is False
    assert [message["type"] for message in socket.sent] == ["queue_event"]
    event = socket.sent[0]["data"]
    assert event["type"] == "error"
    assert event["data"]["code"] == "QUEUE_STATUS_UNAVAILABLE"
    assert "no such table" in event["data"]["message"]


@pytest.mark.asyncio
async def test_an_ongoing_outage_is_announced_once_not_every_tick():
    """The client's queue-error toast has no timeout, so a tick that re-sends it
    every five seconds buries the screen while the queue is already down."""
    socket = _RecordingSocket()

    with patch(
        "loregarden.api.queue_events._snapshot",
        AsyncMock(side_effect=RuntimeError("still down")),
    ):
        healthy = await _send_snapshot(socket)
        healthy = await _send_snapshot(socket, notify_failure=healthy)
        await _send_snapshot(socket, notify_failure=healthy)

    assert len(socket.sent) == 1


@pytest.mark.asyncio
async def test_a_recovered_read_goes_back_to_snapshots():
    """The socket stays up through an outage, so recovery must need no reconnect."""
    socket = _RecordingSocket()

    with patch(
        "loregarden.api.queue_events._snapshot",
        AsyncMock(side_effect=[RuntimeError("down"), {"queue_length": 0}]),
    ):
        healthy = await _send_snapshot(socket)
        healthy = await _send_snapshot(socket, notify_failure=healthy)

    assert healthy is True
    assert [message["type"] for message in socket.sent] == ["queue_event", "queue_status"]


def test_the_socket_does_not_close_when_the_first_snapshot_fails(ws_client):
    """Closing would look exactly like a backend restart, and the client would
    reconnect straight into the same failure without ever reporting it."""
    with (
        patch(
            "loregarden.api.queue_events.build_queue_status",
            Mock(side_effect=RuntimeError("no such table: queued_runs")),
        ),
        ws_client.websocket_connect("/ws/queue") as socket,
    ):
        message = socket.receive_json()

    assert message["type"] == "queue_event"
    assert message["data"]["data"]["code"] == "QUEUE_STATUS_UNAVAILABLE"


@pytest.mark.asyncio
async def test_the_snapshot_read_does_not_run_on_the_event_loop():
    """The regression this pins: `build_queue_status` is a dozen blocking SQLite
    reads, and this handler runs on the event loop.

    Ticking one on the loop every REFRESH_INTERVAL_SECONDS, per open socket,
    stalled every other request in the process — measured against the running
    server, a bare 404 probe went from ~10ms to 39s while the queue snapshot was
    under load. A board full of pending requests was that, not a slow network.
    """
    read_on: list[int] = []

    def record(_session):
        read_on.append(threading.get_ident())
        return {"queue_length": 0}

    with patch("loregarden.api.queue_events.build_queue_status", record):
        await _snapshot()

    assert read_on and read_on[0] != threading.get_ident()


def test_the_polled_queue_endpoints_are_not_declared_async():
    """Same invariant, on the HTTP side.

    A sync FastAPI handler runs in the threadpool; an `async def` one runs on the
    event loop. These handlers do nothing but blocking SQLite reads, so being
    declared `async` is the whole defect — and `/parallel/status` is polled every
    five seconds by every tab that falls back from the socket.
    """
    for handler in (
        parallel.get_parallel_status,
        parallel.get_active_runs,
        parallel.get_queued_runs,
        queue_management.get_queue_info,
    ):
        assert not inspect.iscoroutinefunction(handler), handler.__qualname__


# --- a tab closed mid-send is a disconnect, not a failure ---------------------


class _ClosingSocket:
    """A socket whose viewer left as the server wrote to it.

    uvloop refuses the write with a bare RuntimeError; the receive side then
    reports the close (or, with `left=False`, never does: a real fault). It
    reports it only once the send has failed, so the handler always meets the
    refused write before the close, the order the live log showed.
    """

    def __init__(self, *, left: bool):
        self.left = left
        self.headers: dict = {}
        self.query_params: dict = {}
        self._send_refused = asyncio.Event()

    async def accept(self) -> None:
        return None

    async def send_json(self, payload: dict) -> None:
        self._send_refused.set()
        raise RuntimeError(
            "unable to perform operation on <TCPTransport closed=True>; the handler is closed"
        )

    async def receive_text(self) -> str:
        if self.left:
            await self._send_refused.wait()
            raise WebSocketDisconnect(code=1001)
        await asyncio.Event().wait()
        return ""


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [True, False])
async def test_a_send_that_loses_the_race_with_a_closing_tab_is_not_logged_as_a_failure(
    left, caplog
):
    """Seen in the live log as "Queue socket failed" with a uvloop traceback,
    for an ordinary closed tab. A send that fails while the viewer is still
    there is a real fault and is still logged."""
    socket = _ClosingSocket(left=left)

    with (
        patch("loregarden.api.queue_events.websocket_token_ok", return_value=True),
        patch("loregarden.api.queue_events._snapshot", AsyncMock(return_value={})),
        caplog.at_level(logging.WARNING, logger="loregarden.api.queue_events"),
    ):
        await queue_events.queue_socket(socket)

    failures = [r for r in caplog.records if r.getMessage() == "Queue socket failed"]
    assert len(failures) == (0 if left else 1)


def test_two_extended_runs_in_one_burst_are_both_forwarded(ws_client):
    """They carry a lease, not a run, so a key on the run alone would merge them."""
    with ws_client.websocket_connect("/ws/queue") as socket:
        socket.receive_json()  # the connect snapshot
        for lease in ("lease-1", "lease-2"):
            emit_time_limit_extended(lease, label=lease, progress="", ticket_id=None)
        forwarded = []
        while len(forwarded) < 2:
            message = socket.receive_json()
            if message["type"] == "queue_event":
                forwarded.append(message["data"]["data"]["leaseId"])

    assert forwarded == ["lease-1", "lease-2"]
