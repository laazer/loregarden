"""`start_in_background`: every scheduled turn's thread rules, pinned once."""

from __future__ import annotations

import threading
from unittest import mock

import pytest
from loregarden.core import background
from loregarden.core.background import InlineSwitch, start_in_background

_WAIT_SECONDS = 10.0


def _recorder():
    """A target that records where and how it ran, and signals when it has."""
    seen: dict[str, object] = {}
    done = threading.Event()

    def target(value: str, *, label: str) -> None:
        current = threading.current_thread()
        seen.update(value=value, label=label, ident=current.ident, name=current.name)
        seen["daemon"] = current.daemon
        done.set()

    return target, seen, done


def test_with_its_switch_off_the_work_runs_on_a_named_daemon_thread():
    target, seen, done = _recorder()
    with mock.patch.dict("os.environ", {InlineSwitch.RUNS.value: "0"}):
        start_in_background(target, ("v",), name="loregarden-test-1", kwargs={"label": "l"})

    assert done.wait(_WAIT_SECONDS), "the work never ran"
    assert seen["ident"] != threading.get_ident(), "ran on the caller's thread"
    assert seen["name"] == "loregarden-test-1"
    assert seen["daemon"] is True, "a non-daemon thread keeps a stopping process alive"
    assert (seen["value"], seen["label"]) == ("v", "l")


def test_with_its_switch_on_the_work_has_finished_when_the_call_returns():
    target, seen, done = _recorder()
    with mock.patch.dict("os.environ", {InlineSwitch.RUNS.value: "1"}):
        start_in_background(target, ("v",), name="unused", kwargs={"label": "l"})

    assert done.is_set()
    assert seen["ident"] == threading.get_ident()


def test_each_switch_covers_only_its_own_work():
    target, seen, done = _recorder()
    env = {InlineSwitch.RUNS.value: "1", InlineSwitch.ORCHESTRATION.value: "0"}
    with mock.patch.dict("os.environ", env):
        start_in_background(
            target,
            ("v",),
            name="loregarden-test-orch",
            kwargs={"label": "l"},
            inline_when=InlineSwitch.ORCHESTRATION,
        )

    assert done.wait(_WAIT_SECONDS)
    assert seen["ident"] != threading.get_ident(), "the RUNS switch made orchestration inline"


def test_a_thread_that_cannot_start_raises_to_the_caller():
    """Callers holding an in-flight guard release it on this; swallowing it would strand them."""
    with (
        mock.patch.dict("os.environ", {InlineSwitch.RUNS.value: "0"}),
        mock.patch.object(background.threading, "Thread") as thread,
    ):
        thread.return_value.start.side_effect = RuntimeError("can't start new thread")
        with pytest.raises(RuntimeError):
            start_in_background(lambda: None, name="loregarden-test-2")
