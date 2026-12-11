"""`merge-queue wait` ends on the entry's verdict, or says why it has none.

Waiting on a landing meant a hand-written polling loop per wait, and a loop
reading the database cannot tell "still testing" from "the server that runs the
queue is gone". These drive `wait_for_entry` over a real entry read through
`entry_detail`, with the clock and sleep faked; each sleep plays the next step.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from loregarden.cli import merge_queue as merge_queue_cli
from loregarden.cli.main import build_parser
from loregarden.cli.merge_queue import EXIT_WAIT_STOPPED
from loregarden.models.domain import MergeQueueEntry, MergeQueueState, Workspace
from loregarden.services.merge_queue_requests import entry_detail
from loregarden.services.merge_queue_wait import (
    EntryDidNotMerge,
    HealthProbe,
    ServerHealth,
    WaitPolicy,
    WaitStopped,
    wait_for_entry,
)
from sqlmodel import Session
from tests.factories import make_workspace

POLICY = WaitPolicy(poll_seconds=30, timeout_seconds=3600, unreachable_seconds=600)


@pytest.fixture(name="entry")
def entry_fixture(db_session: Session) -> MergeQueueEntry:
    workspace: Workspace = make_workspace(db_session, slug="queue-wait")
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        pr_number=935,
        pr_url="https://github.com/o/r/pull/935",
        pr_head_branch="claude/x",
        source_branch="claude/x",
        head_sha="a" * 40,
        position=1,
        state=MergeQueueState.QUEUED,
        detail="waiting its turn",
    )
    db_session.add(entry)
    db_session.commit()
    db_session.refresh(entry)
    return entry


class Harness:
    """A clock that each sleep advances, and a script of steps the sleeps play."""

    def __init__(self, session: Session, entry: MergeQueueEntry, steps: list[Callable[[], None]]):
        self.session = session
        self.entry = entry
        self.steps = list(steps)
        self.now = 0.0
        self.health = HealthProbe(ServerHealth.UP)
        self.reports: list[str] = []

    def move(self, state: MergeQueueState, detail: str) -> Callable[[], None]:
        def step() -> None:
            self.entry.state = state
            self.entry.detail = detail
            self.session.add(self.entry)
            self.session.commit()

        return step

    def server(self, health: ServerHealth) -> Callable[[], None]:
        reason = {ServerHealth.SLOW: "took longer than 5 s", ServerHealth.DOWN: "refused"}
        probe = HealthProbe(health, reason.get(health, ""))

        def step() -> None:
            self.health = probe

        return step

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.steps:
            self.steps.pop(0)()

    def wait(self):
        return wait_for_entry(
            lambda: entry_detail(self.session, self.entry.id, live=False),
            lambda: self.health,
            self.reports.append,
            POLICY,
            sleep=self.sleep,
            clock=lambda: self.now,
        )


def _noop() -> None:
    return None


def test_returns_the_merged_entry_and_reports_each_change_once(
    db_session: Session, entry: MergeQueueEntry
):
    harness = Harness(db_session, entry, [])
    harness.steps = [
        _noop,
        harness.move(MergeQueueState.TESTING, "checks running"),
        _noop,
        harness.move(MergeQueueState.MERGED, "merged as abc"),
    ]

    done = harness.wait()

    assert done.state is MergeQueueState.MERGED
    assert harness.reports == [
        "queued | waiting its turn",
        "testing | checks running",
        "merged | merged as abc",
    ]


@pytest.mark.parametrize(
    "stopped", [MergeQueueState.FAILED, MergeQueueState.TIMED_OUT, MergeQueueState.WITHDRAWN]
)
def test_an_entry_that_stops_without_merging_raises_with_its_reason(
    db_session: Session, entry: MergeQueueEntry, stopped: MergeQueueState
):
    harness = Harness(db_session, entry, [])
    harness.steps = [harness.move(stopped, "conflicts with main")]

    with pytest.raises(EntryDidNotMerge) as raised:
        harness.wait()

    assert raised.value.entry.state is stopped
    assert raised.value.entry.detail == "conflicts with main"


def test_a_server_gone_for_the_unreachable_window_ends_the_wait(
    db_session: Session, entry: MergeQueueEntry
):
    harness = Harness(db_session, entry, [])
    harness.steps = [harness.server(ServerHealth.DOWN)]

    with pytest.raises(WaitStopped, match="has been down for 10 min"):
        harness.wait()

    # Down from the first probe after 30 s, given up 600 s later.
    assert harness.now == pytest.approx(30 + 600)


def test_a_server_that_comes_back_resets_the_unreachable_window(
    db_session: Session, entry: MergeQueueEntry
):
    harness = Harness(db_session, entry, [])
    down_for_most_of_the_window = (
        [harness.server(ServerHealth.DOWN)] + [_noop] * 18 + [harness.server(ServerHealth.UP)]
    )
    harness.steps = [*down_for_most_of_the_window, harness.move(MergeQueueState.MERGED, "merged")]

    assert harness.wait().state is MergeQueueState.MERGED


def test_a_live_entry_at_the_deadline_ends_the_wait(db_session: Session, entry: MergeQueueEntry):
    harness = Harness(db_session, entry, [])

    with pytest.raises(WaitStopped, match="still queued"):
        harness.wait()

    assert harness.now == pytest.approx(POLICY.timeout_seconds)


def _server_lines(reports: list[str]) -> list[str]:
    return [line for line in reports if line.startswith("the server")]


def test_a_slow_server_is_reported_once_and_never_ends_the_wait(
    db_session: Session, entry: MergeQueueEntry
):
    harness = Harness(db_session, entry, [])
    slow_for_twice_the_window = [harness.server(ServerHealth.SLOW)] + [_noop] * 40
    harness.steps = [*slow_for_twice_the_window, harness.move(MergeQueueState.MERGED, "merged")]

    assert harness.wait().state is MergeQueueState.MERGED
    assert _server_lines(harness.reports) == [
        "the server that runs the merge queue is slow: took longer than 5 s; it is up, "
        "so the queue may still be moving"
    ]


def test_down_then_back_says_which_and_how_long_it_lasted(
    db_session: Session, entry: MergeQueueEntry
):
    harness = Harness(db_session, entry, [])
    harness.steps = [
        harness.server(ServerHealth.DOWN),
        *[_noop] * 3,
        harness.server(ServerHealth.UP),
        harness.move(MergeQueueState.MERGED, "merged"),
    ]

    harness.wait()

    assert _server_lines(harness.reports) == [
        "the server that runs the merge queue is down: refused",
        "the server that runs the merge queue answers /health again, after 2 min",
    ]


def test_a_server_slow_between_two_down_spells_restarts_the_down_clock(
    db_session: Session, entry: MergeQueueEntry
):
    """Answering slowly proves it is alive, so ten minutes down means ten in a row."""
    harness = Harness(db_session, entry, [])
    down_most_of_the_window = [harness.server(ServerHealth.DOWN)] + [_noop] * 18
    harness.steps = [
        *down_most_of_the_window,
        harness.server(ServerHealth.SLOW),
        *down_most_of_the_window,
        harness.move(MergeQueueState.MERGED, "merged"),
    ]

    assert harness.wait().state is MergeQueueState.MERGED


def test_the_cli_registers_wait_with_its_no_verdict_exit_code():
    args = build_parser().parse_args(["merge-queue", "wait", "some-entry"])

    assert args.entry_id == "some-entry"
    assert args.run.__module__ == "loregarden.cli.merge_queue"
    # Distinct from 1 (the entry stopped) so a caller can tell the two apart.
    assert EXIT_WAIT_STOPPED not in {0, 1, 2}


def _answering(status: int) -> Iterator[str]:
    class Health(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Health)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(name="healthy")
def healthy_fixture() -> Iterator[str]:
    yield from _answering(200)


@pytest.fixture(name="failing")
def failing_fixture() -> Iterator[str]:
    yield from _answering(503)


@pytest.fixture(name="silent")
def silent_fixture(monkeypatch) -> Iterator[str]:
    """Takes the connection (the kernel's backlog does) and never answers."""
    monkeypatch.setattr(merge_queue_cli, "PROBE_TIMEOUT_SECONDS", 0.3)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        listener.close()


@pytest.fixture(name="closed")
def closed_fixture() -> str:
    """A port nothing listens on: the connection is refused."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return f"http://127.0.0.1:{port}"


def test_the_probe_reads_a_200_as_up(healthy):
    assert merge_queue_cli._probe_server(healthy).health is ServerHealth.UP


def test_the_probe_reads_a_silent_server_as_slow_not_down(silent):
    probe = merge_queue_cli._probe_server(silent)

    assert probe.health is ServerHealth.SLOW
    assert "longer than" in probe.reason


def test_the_probe_reads_a_refused_connection_as_down(closed):
    probe = merge_queue_cli._probe_server(closed)

    assert probe.health is ServerHealth.DOWN
    assert "refused" in probe.reason.lower()


def test_the_probe_reads_a_failing_answer_as_down(failing):
    probe = merge_queue_cli._probe_server(failing)

    assert probe.health is ServerHealth.DOWN
    assert "503" in probe.reason
