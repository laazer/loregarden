"""The crash-point tracer itself: what it counts, and whose boundaries it counts.

A flow may start a background thread that writes on a wall-clock interval
(`ProgressSync`). How many of its writes land inside one run, and where they
fall among the flow's own, is timing — so tracing them would turn every pinned
prefix into a stopwatch reading, and arming a crash on one would raise `Crash`
inside that thread rather than in the flow.
"""

from __future__ import annotations

import threading

import pytest
from tests.crashpoints import Crash, Tracer


def _hit_on_another_thread(tracer: Tracer, label: str) -> BaseException | None:
    """Cross a write boundary from a thread the tracer does not own."""
    raised: list[BaseException] = []

    def cross() -> None:
        try:
            tracer.hit("commit", label, writes=True)
        except BaseException as exc:  # noqa: BLE001 - the point is what reached the thread
            raised.append(exc)

    thread = threading.Thread(target=cross)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive(), "the off-thread hit did not return"
    return raised[0] if raised else None


def test_a_background_threads_write_is_not_in_the_trace() -> None:
    tracer = Tracer(None)
    tracer.hit("fs", "fs replace", writes=True)
    _hit_on_another_thread(tracer, "commit@capacity_progress.record_progress")
    tracer.hit("fs", "fs replace", writes=True)

    assert [point.name for point in tracer.writes] == ["fs replace#1", "fs replace#2"]


def test_a_background_threads_write_is_counted_and_named() -> None:
    from tests.crashpoints import describe_offthread

    tracer = Tracer(None)
    _hit_on_another_thread(tracer, "commit@capacity_progress.record_progress")
    _hit_on_another_thread(tracer, "commit@capacity_progress.record_progress")

    assert tracer.offthread == {"commit@capacity_progress.record_progress": 2}
    assert "commit@capacity_progress.record_progressx2" in describe_offthread(tracer)
    assert describe_offthread(Tracer(None)) == ""


def test_the_armed_crash_fires_in_the_flow_and_not_in_a_background_thread() -> None:
    tracer = Tracer(2)
    tracer.hit("fs", "fs replace", writes=True)

    assert _hit_on_another_thread(tracer, "commit@capacity_progress.record_progress") is None

    with pytest.raises(Crash) as caught:
        tracer.hit("commit", "commit@land_verification.record_land_verification", writes=True)
    assert caught.value.point.name == "commit@land_verification.record_land_verification#1"
