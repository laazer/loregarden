"""The memory limit on launched instances, against real processes.

A preview server grew to 56 GB on 2026-12-30 with nothing watching it. What has to
hold: the whole tree is measured (the server is a child of `uv`), going over kills
all of it and leaves the reason on the record, and nothing else is touched.
"""

from __future__ import annotations

import fcntl
import logging
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from lore_eden.instances import (
    CommandTemplate,
    FileInstanceRegistry,
    InstanceKind,
    InstanceManager,
    InstanceRecord,
    InstanceState,
    LaunchRequest,
    TemplateCatalog,
    register_self,
)
from loregarden.config import settings
from loregarden.core.memory_footprint import can_measure, footprint_bytes
from loregarden.core.process_tree import descendants, read_parents
from loregarden.services import instance_memory
from loregarden.services.instance_memory import stop_over_limit, tree_footprint_mb

pytestmark = pytest.mark.skipif(not can_measure(), reason="no memory footprint on this platform")

HELD_MB = 150
LIMIT_MB = 100.0
_HOLD = f"b = bytearray({HELD_MB} * 2**20); b[::4096] = b'x' * len(b[::4096])"
_SERVE = (
    "import http.server, sys; "
    "http.server.HTTPServer((sys.argv[1], int(sys.argv[2])), "
    "http.server.SimpleHTTPRequestHandler).serve_forever()"
)
#: As `uv run uvicorn` is: a small parent, and the memory in the child it waits for.
_PARENT = "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])"


def _template(name: str, server: str, cwd: Path) -> CommandTemplate:
    return CommandTemplate(
        project="loregarden",
        name=name,
        kind=InstanceKind.SERVER,
        command=[sys.executable, "-c", _PARENT, server, "{host}", "{port}"],
        cwd=str(cwd),
        health_path="/",
        port_range=(8300, 8999),
        ready_timeout_seconds=15,
    )


@pytest.fixture(name="manager")
def manager_fixture(tmp_path: Path) -> Iterator[InstanceManager]:
    """``hungry`` holds HELD_MB in a child process; ``small`` serves and holds nothing."""
    catalog = TemplateCatalog()
    catalog.register(_template("hungry", f"{_HOLD}; {_SERVE}", tmp_path))
    catalog.register(_template("small", _SERVE, tmp_path))
    built = InstanceManager(FileInstanceRegistry(tmp_path / "registry"), catalog)
    with open(Path(tempfile.gettempdir()) / "loregarden-test-instance-ports.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield built
        for view in built.list().instances:
            if view.managed:
                built.stop(view.id)


def _launch(manager: InstanceManager, template: str, owner: str | None = None) -> InstanceRecord:
    view = manager.wait_ready(manager.launch(LaunchRequest(template=template, owner=owner)).id)
    assert view.state == InstanceState.READY, view.last_error
    record = manager.registry.get(view.id)
    assert record is not None
    return record


def _gone_within(seconds: float, manager: InstanceManager, pids: set[int]) -> bool:
    """Whether every pid leaves the process table, reading the instances as the server does.

    The read is what collects the launched process: one that dies between the manager's
    own two checks is reported exited, and stays a zombie until the next read.
    """
    deadline = time.monotonic() + seconds
    while pids & read_parents().keys():
        if time.monotonic() >= deadline:
            return False
        manager.list()
        time.sleep(0.05)
    return True


def test_a_childs_memory_counts_and_an_exited_process_holds_none(manager: InstanceManager) -> None:
    record = _launch(manager, "hungry")
    assert footprint_bytes(record.pid) < HELD_MB * 2**20
    assert tree_footprint_mb(record.pid, read_parents()) > HELD_MB

    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    assert footprint_bytes(gone.pid) == 0


def test_over_the_limit_the_whole_tree_dies_and_the_record_says_why(
    manager: InstanceManager, caplog: pytest.LogCaptureFixture
) -> None:
    # An owner, as the runaway had: a live run does not excuse the memory.
    hungry = _launch(manager, "hungry", owner="a-live-run")
    small = _launch(manager, "small")
    tree = {hungry.pid} | descendants(hungry.pid, read_parents())
    assert len(tree) == 2

    with caplog.at_level(logging.WARNING, logger=instance_memory.__name__):
        stops = stop_over_limit(manager, limit_mb=LIMIT_MB)

    assert [(stop.id, stop.stopped) for stop in stops] == [(hungry.id, True)]
    # Init reaps the orphaned child in its own time; what must not happen is it living on.
    assert _gone_within(5.0, manager, tree), "part of the tree outlived the kill"
    view = manager.get(hungry.id)
    assert view.state == InstanceState.EXITED
    assert view.last_error is not None and "over the 0.1 GB limit" in view.last_error
    assert view.exit_code == -9
    assert any(hungry.id in message and "over the" in message for message in caplog.messages)
    assert manager.get(small.id).state == InstanceState.READY
    assert stop_over_limit(manager, limit_mb=LIMIT_MB) == []


def test_a_main_server_and_another_hosts_instance_are_left_alone(manager: InstanceManager) -> None:
    foreign = _launch(manager, "hungry")
    manager.registry.put(foreign.model_copy(update={"template": "someone-else/server"}))
    main = register_self(
        manager.registry,
        project="loregarden",
        name="main",
        kind=InstanceKind.SERVER,
        host="127.0.0.1",
        port=8000,
    )
    assert main is not None
    try:
        assert stop_over_limit(manager, limit_mb=0.001) == []
    finally:
        main.release()
    assert manager.get(foreign.id).state == InstanceState.READY


def test_a_kill_that_fails_is_said_on_the_record(
    manager: InstanceManager, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    record = _launch(manager, "hungry")

    def refused(_root: int) -> None:
        raise PermissionError(1, "not permitted")

    monkeypatch.setattr(instance_memory, "kill_tree", refused)
    with caplog.at_level(logging.WARNING, logger=instance_memory.__name__):
        stops = stop_over_limit(manager, limit_mb=LIMIT_MB)

    assert [stop.stopped for stop in stops] == [False]
    view = manager.get(record.id)
    assert view.state == InstanceState.READY
    assert view.last_error is not None and "could not be stopped" in view.last_error
    assert "not permitted" in caplog.text


def test_one_unmeasurable_instance_is_reported_and_the_rest_are_still_watched(
    manager: InstanceManager, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    unreadable = _launch(manager, "small")
    hungry = _launch(manager, "hungry")

    def measure(root: int, parents: dict[int, int]) -> float:
        if root == unreadable.pid:
            raise PermissionError(1, "not permitted")
        return tree_footprint_mb(root, parents)

    monkeypatch.setattr(instance_memory, "tree_footprint_mb", measure)
    with caplog.at_level(logging.WARNING, logger=instance_memory.__name__):
        stops = stop_over_limit(manager, limit_mb=LIMIT_MB)

    assert [stop.id for stop in stops] == [hungry.id]
    assert f"could not measure the memory of instance {unreadable.id}" in caplog.text


@pytest.mark.parametrize(("limit", "seconds"), [(0, 5.0), (-1, 5.0), (4096, 0), (4096, -5)])
def test_either_setting_at_zero_or_below_turns_the_watch_off(
    monkeypatch: pytest.MonkeyPatch, limit: float, seconds: float
) -> None:
    monkeypatch.setattr(settings, "instance_memory_limit_mb", limit)
    monkeypatch.setattr(settings, "instance_memory_check_seconds", seconds)
    assert instance_memory.start_instance_memory_loop() is None
