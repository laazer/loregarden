"""A turn killed by its timeout hands back what the CLI wrote before the kill.

Both integration merge turns on lg-milestone-that-1216 (2026-10-19) were killed
at 900s, and the runner raised a bare `TimeoutError`: each run's stdout was
empty, so nothing showed that both had already resolved their conflicts.
"""

from __future__ import annotations

import json
import subprocess
import time
from enum import Enum
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.models.domain import Workspace
from loregarden.services import cli_agent_runner
from loregarden.services.chat_thinking import ChatTurnThinkingSink
from loregarden.services.cli_agent_runner import CliTurnTimeout
from loregarden.services.triage_service import TRIAGE_CLI_PROFILE
from sqlmodel import Session

SAID = json.dumps(
    {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": "Resolved shared.txt; running tests."}]},
    }
)


def _hanging_cli(first_line: str, written: Path) -> list[str]:
    """A CLI that writes one line, marks `written`, and then never finishes.

    The process is real because the runner's kill and its read of the pipe
    afterwards are what is under test. `sleep 60` only keeps it alive until the
    kill; no test waits on it, or on any wall-clock deadline.
    """
    return [
        "/bin/sh",
        "-c",
        'printf "%s\\n" "$1"; : > "$2"; exec sleep 60',
        "sh",
        first_line,
        str(written),
    ]


class Deadline(Enum):
    """How the turn's deadline passes.

    MOCKED fakes the runner's own time check: its clock (streamed turn) or
    `communicate`'s timeout (buffered turn) reports the deadline passed at the
    first look. ZERO is a real deadline of 0s. Neither waits, and in both the
    CLI has written before the runner starts its clock (`_popen_once_written`):
    on lg-carry-product-896's land verify, at load 17.78 per cpu, a real 1s
    deadline passed before `sh` had printed, and the test measured the host.
    """

    MOCKED = 1
    ZERO = 0


def _popen_once_written(written: Path, deadline: Deadline):
    """`subprocess.Popen` that returns only once the CLI has written its line.

    MOCKED also makes the first `communicate(timeout=...)` raise as a passed
    timeout does; the kill and the read that follow are real.
    """
    real = subprocess.Popen

    def spawn(*args, **kwargs):
        proc = real(*args, **kwargs)
        give_up = time.monotonic() + 60
        while not written.exists():
            assert time.monotonic() < give_up, "the fake CLI never wrote its line"
            time.sleep(0.01)
        if deadline is Deadline.MOCKED:
            communicate = proc.communicate

            def expire_first(input=None, timeout=None):  # noqa: A002 - Popen's own name
                if timeout is not None:
                    raise subprocess.TimeoutExpired(proc.args, timeout)
                return communicate(input=input)

            proc.communicate = expire_first
        return proc

    return spawn


def _clock(deadline: Deadline):
    """The runner's `time.time`: past any deadline from its second reading, when MOCKED."""
    if deadline is Deadline.ZERO:
        return time.time
    readings = iter([0.0])
    return lambda: next(readings, 1e9)


@pytest.fixture(name="hanging_turn")
def hanging_turn_fixture(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def run(first_line: str, deadline: Deadline, sink=None) -> CliTurnTimeout:
        written = tmp_path / "written"
        invocation = CliInvocation(argv=_hanging_cli(first_line, written), cwd=str(repo))
        with (
            mock.patch.object(
                cli_agent_runner.subprocess, "Popen", _popen_once_written(written, deadline)
            ),
            mock.patch.object(cli_agent_runner.time, "time", _clock(deadline)),
            mock.patch.object(cli_agent_runner, "resolve_workspace_root", return_value=repo),
            mock.patch.object(cli_agent_runner, "get_agent", return_value={"timeout": 1}),
            mock.patch.object(cli_agent_runner, "build_triage_invocation", return_value=invocation),
            mock.patch.object(
                cli_agent_runner, "resolve_agent_timeout", return_value=deadline.value
            ),
        ):
            with pytest.raises(CliTurnTimeout) as raised:
                cli_agent_runner.run_cli_agent_turn(
                    TRIAGE_CLI_PROFILE,
                    workspace=Workspace(slug="test", name="Test"),
                    prompt="do the thing",
                    thinking_sink=sink,
                )
        return raised.value

    return run


@pytest.mark.parametrize("deadline", list(Deadline), ids=lambda d: d.name.lower())
def test_an_unwatched_turn_keeps_what_it_wrote(hanging_turn, deadline):
    timeout = hanging_turn("Resolved shared.txt; running tests.", deadline)

    assert f"timed out after {deadline.value}s" in str(timeout)
    assert timeout.output.strip() == "Resolved shared.txt; running tests."


@pytest.mark.parametrize("deadline", list(Deadline), ids=lambda d: d.name.lower())
def test_a_streamed_turn_keeps_what_it_wrote(hanging_turn, deadline, db_session: Session):
    """The line is in the pipe and the deadline passes before the loop reads it,
    which is what a loaded host does to a turn: raising with only the lines read
    so far returned ''."""
    sink = ChatTurnThinkingSink(f"timeout-{deadline.name}")
    timeout = hanging_turn(SAID, deadline, sink=sink)
    sink.close()

    assert f"timed out after {deadline.value}s" in str(timeout)
    assert json.loads(timeout.output) == json.loads(SAID)
