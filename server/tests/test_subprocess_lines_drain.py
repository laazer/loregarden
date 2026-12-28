"""`SubprocessLineReader.drain`: the rest of a pipe whose writer is gone."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess

from loregarden.services.subprocess_lines import SubprocessLineReader


def test_drain_returns_every_line_and_a_last_one_with_no_newline():
    read, write = os.pipe()
    os.write(write, b"one\ntwo\nthree")
    os.close(write)
    with os.fdopen(read, "rb", buffering=0) as stdout:
        assert SubprocessLineReader(stdout).drain() == ["one\n", "two\n", "three\n"]


def test_drain_stops_when_a_child_holds_the_pipe_open():
    """End of file never comes while a grandchild keeps the write end, so drain must
    stop on quiet instead. Proven without a clock: when drain returns, the grandchild
    that holds the pipe is still alive, so end of file cannot have been what ended it."""
    proc = subprocess.Popen(
        ["/bin/sh", "-c", 'printf "said\\n"; sleep 600 & echo $! >&2'],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    holder = int(proc.stderr.readline())
    proc.wait()
    try:
        assert SubprocessLineReader(proc.stdout).drain(quiet=0.2) == ["said\n"]
        os.kill(holder, 0)  # still alive: raises ProcessLookupError otherwise
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(holder, signal.SIGKILL)
        proc.stdout.close()
        proc.stderr.close()
