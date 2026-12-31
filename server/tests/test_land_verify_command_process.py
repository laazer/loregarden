"""How a land verification command runs: its worker grant, and how a timeout ends it.

lg-milestone-that-2196's first landing ran the configured `pytest -n auto` for
1800s and was refused with an empty report. Two things made that worse than it
had to be, and these pin both:

- `-n auto` started one worker per core whatever capacity the check was
  granted, so the check added to the overload that made it slow.
- `subprocess.run` killed only `uv run` on timeout. pytest and its workers kept
  running under the retry, and everything the suite had printed was dropped.
"""

from __future__ import annotations

import os
import shlex
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import DockerFootprint, GateOutcome
from loregarden.services import land_verification
from loregarden.services.capacity import time_extension
from loregarden.services.capacity.capacity_progress import PROGRESS_ENV, extension_marker
from loregarden.services.capacity.docker_capacity import resolve_weights
from loregarden.services.land_verification import run_verify_command

SLOW_TREE = """
import subprocess, sys, time
print("reached the slow part", flush=True)
subprocess.Popen([sys.executable, "-c",
    "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)",
    sys.argv[1]])
time.sleep(60)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_until(condition, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def test_pytest_n_auto_is_sized_by_the_grant(tmp_path: Path) -> None:
    probe = shlex.join(
        [
            sys.executable,
            "-c",
            "import os; print(os.environ['LOREGARDEN_CAPACITY_WORKERS'],"
            " os.environ['PYTEST_XDIST_AUTO_NUM_WORKERS'])",
        ]
    )
    cpus, _ = resolve_weights(DockerFootprint.STACK)

    outcome = run_verify_command(probe, tmp_path, footprint=DockerFootprint.STACK)

    assert outcome.outcome is GateOutcome.PASSED, outcome
    assert outcome.output.split() == [str(int(cpus))] * 2


def test_a_timeout_kills_the_whole_tree_and_keeps_what_it_printed(tmp_path: Path) -> None:
    script = tmp_path / "slow_tree.py"
    script.write_text(SLOW_TREE)
    pid_file = tmp_path / "grandchild.pid"
    command = shlex.join([sys.executable, str(script), str(pid_file)])

    # The grandchild sleeps twice as long as its parent, so a timeout that only
    # waits the tree out still finds it alive below, rather than passing slowly.
    with mock.patch.object(land_verification, "LAND_VERIFY_TIMEOUT_SECONDS", 3):
        outcome = run_verify_command(command, tmp_path, footprint=DockerFootprint.NONE)

    assert outcome.outcome is GateOutcome.UNAVAILABLE and not outcome.ok, outcome
    assert "timed out after 3s" in outcome.detail
    assert "reached the slow part" in outcome.output
    assert pid_file.exists(), "the grandchild never started, so nothing was tested"
    grandchild = int(pid_file.read_text())
    assert _wait_until(lambda: not _alive(grandchild)), (
        f"pid {grandchild} outlived the timeout that refused its land"
    )


@pytest.mark.parametrize("hangs", [False, True])
def test_a_landing_still_progressing_goes_past_the_limit_until_it_stalls(
    tmp_path: Path, hangs: bool
) -> None:
    progress = tmp_path / "progress.json"
    # Reports once, as a suite does when a test finishes, then runs until it is let
    # past the limit, or for good.
    extended = shlex.quote(str(extension_marker(progress)))
    then = "sleep 120" if hangs else f"until [ -e {extended} ]; do sleep 0.05; done"
    command = shlex.join(["sh", "-c", f"echo '{{}}' > {shlex.quote(str(progress))}; {then}"])

    with (
        mock.patch.object(land_verification, "LAND_VERIFY_TIMEOUT_SECONDS", 1),
        mock.patch.object(time_extension, "STALL_SECONDS", 3 if hangs else 60),
    ):
        outcome = run_verify_command(
            command,
            tmp_path,
            footprint=DockerFootprint.NONE,
            extra_env={PROGRESS_ENV: str(progress)},
        )

    assert outcome.ok is not hangs, outcome
    assert extension_marker(progress).exists()
    if hangs:
        assert "had stopped reporting progress" in outcome.detail


def _runs_until(prints_until: float) -> float:
    """When a command that prints on every look until ``prints_until`` is stopped, on a
    clock only the looks move. The limit is 2700s."""
    clock = mock.Mock()
    clock.monotonic.return_value = 0.0
    with mock.patch.object(time_extension, "time", clock):
        deadline = time_extension.Deadline(None, limit=2700)
        printed = 0
        while True:
            clock.monotonic.return_value += max(deadline.next_look(), 0.01)
            now = clock.monotonic.return_value
            printed += now <= prints_until
            if not deadline.goes_on(printed=printed):
                return now


@pytest.mark.parametrize(
    ("prints_until", "stopped_at"),
    [
        (0, 2700),
        (2000, 2700),
        (2600, 2600 + time_extension.STALL_SECONDS),
        (5000, 5000 + time_extension.STALL_SECONDS),
        (float("inf"), 2700 * time_extension.MOST_LIMITS),
    ],
    ids=["silent", "quiet before the limit", "near it", "well past it", "for good"],
)
def test_a_suite_that_only_prints_goes_past_the_limit_until_it_goes_quiet(
    prints_until: float, stopped_at: float
) -> None:
    """loremaker's suite reports to no file; it was 40 minutes in and still passing tests."""
    assert _runs_until(prints_until) == pytest.approx(
        stopped_at, abs=time_extension._LOOK_SECONDS + 1
    )


def test_what_a_command_prints_is_what_keeps_it_going(tmp_path: Path) -> None:
    seen: list[int] = []

    class Recorded(time_extension.Deadline):
        def next_look(self) -> float:
            return 0.05

        def goes_on(self, *, printed: int) -> bool:
            seen.append(printed)
            return printed == 0

    command = shlex.join(["sh", "-c", "echo test 1 passed; exec cat /dev/zero > /dev/null"])
    with mock.patch.object(land_verification, "Deadline", Recorded):
        outcome = run_verify_command(command, tmp_path, footprint=DockerFootprint.NONE)

    assert outcome.outcome is GateOutcome.UNAVAILABLE
    assert seen[-1] == len("test 1 passed\n")
