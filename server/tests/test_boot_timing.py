"""A slow boot names the steps it spent its time in; a usual one says nothing."""

from __future__ import annotations

import logging
from unittest import mock

import pytest
from loregarden.services import boot_timing
from loregarden.services.boot_timing import SLOW_BOOT_SECONDS, BootTimer


def test_a_slow_boot_names_its_slowest_steps(caplog: pytest.LogCaptureFixture):
    now = [0.0]
    with mock.patch.object(boot_timing.time, "monotonic", side_effect=lambda: now[0]):
        timer = BootTimer()
        for name, seconds in [("init_db", 2.0), ("reconcile_once", 150.0), ("seed_database", 1.0)]:
            with timer.step(name):
                now[0] += seconds
        with caplog.at_level(logging.WARNING):
            took = timer.report(logging.getLogger("boot-test"))
    assert took == 153.0
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert message.index("reconcile_once 150s") < message.index("init_db 2s")


def test_a_usual_boot_logs_nothing(caplog: pytest.LogCaptureFixture):
    now = [0.0]
    with mock.patch.object(boot_timing.time, "monotonic", side_effect=lambda: now[0]):
        timer = BootTimer()
        with timer.step("init_db"):
            now[0] += SLOW_BOOT_SECONDS - 1
        with caplog.at_level(logging.WARNING):
            timer.report(logging.getLogger("boot-test"))
    assert caplog.records == []


def test_a_step_that_raises_is_still_timed():
    now = [0.0]
    with mock.patch.object(boot_timing.time, "monotonic", side_effect=lambda: now[0]):
        timer = BootTimer()
        with pytest.raises(RuntimeError), timer.step("init_db"):
            now[0] += 5
            raise RuntimeError("boom")
    assert timer.steps == [("init_db", 5.0)]
