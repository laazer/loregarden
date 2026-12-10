"""Run one child command on behalf of a wrapper that must clean up after it.

A wrapper (`loregarden capacity run`, `loregarden instance run`) holds something
for exactly as long as its command runs — a capacity lease, a registry record —
and must give it back however the command ends. `SignalRelay` makes sure a
SIGTERM or SIGHUP reaches the command instead of killing the wrapper first.
"""

from __future__ import annotations

import signal
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


class Terminated(BaseException):
    """SIGTERM/SIGHUP arrived before the command started.

    A BaseException, like KeyboardInterrupt, so no `except Exception` on the way
    out swallows it, and the wrapper's `finally` still gives back what it holds.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


#: What `SignalRelay.run` returns for a command stopped at its timeout: the
#: status coreutils' `timeout` uses, so a hook reads it the way it reads that.
EXIT_TIMED_OUT = 124
#: How long a timed-out command has between SIGTERM and SIGKILL.
TIMEOUT_GRACE_SECONDS = 10.0


class SignalRelay:
    """Who a SIGTERM, SIGHUP or SIGINT is for, across the whole run.

    Installed before the wrapper takes what it holds, so there is no moment a
    signal kills this process without giving it back. Before the command starts,
    SIGTERM and SIGHUP raise `Terminated` (SIGINT raises KeyboardInterrupt as
    usual), which unwinds through the release. Once it runs they are forwarded to it, and
    this process waits for it to exit so the release still happens. SIGINT is
    not forwarded: Ctrl-C reaches the whole foreground process group, so the
    command already has it, and a second copy reads to pytest as "force quit".
    """

    _FORWARDED = (signal.SIGTERM, signal.SIGHUP)

    def __init__(self) -> None:
        self._child: subprocess.Popen | None = None
        self._previous: dict[int, Any] = {}
        #: The last signal this process forwarded to the command, if any. A
        #: command that then dies of it was stopped by whoever sent it here,
        #: not by the host running out of room.
        self.forwarded: int | None = None
        #: Whether `run` stopped the command for outliving its timeout.
        self.timed_out = False

    def __enter__(self) -> SignalRelay:
        for sig in (*self._FORWARDED, signal.SIGINT):
            self._previous[sig] = signal.getsignal(sig)
        for sig in self._FORWARDED:
            signal.signal(sig, self._on_signal)
        return self

    def __exit__(self, *_exc: object) -> None:
        for sig, handler in self._previous.items():
            signal.signal(sig, handler)

    def _on_signal(self, number: int, _frame: object) -> None:
        if self._child is None:
            raise Terminated(number)
        self.forwarded = number
        self._child.send_signal(number)

    def run(
        self,
        command: Sequence[str],
        env: Mapping[str, str],
        cwd: Path | None,
        *,
        timeout: float | None = None,
    ) -> int:
        """The command's status (128+N for signal N).

        `timeout` bounds how long it runs, not how long anything waited before
        it: past it the command gets SIGTERM, then SIGKILL after
        `TIMEOUT_GRACE_SECONDS`, and the status is `EXIT_TIMED_OUT`. Recorded as
        forwarded, since it was this process that stopped it.
        """
        child = self._start(command, env, cwd)
        try:
            code = child.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.timed_out = True
            self.forwarded = signal.SIGTERM
            _stop(child)
            return EXIT_TIMED_OUT
        return _status(code)

    def run_until(
        self,
        command: Sequence[str],
        env: Mapping[str, str],
        cwd: Path | None,
        *,
        restart_when: Callable[[], bool],
        poll_seconds: float = 1.0,
    ) -> int | None:
        """Like `run` with no timeout, but stops the command and returns None
        when `restart_when()` turns true, so the caller can start it again.

        A signal already forwarded to the command wins over a restart: the
        command is on its way out at someone's request, and its status is
        returned when it exits.
        """
        child = self._start(command, env, cwd)
        while True:
            try:
                return _status(child.wait(timeout=poll_seconds))
            except subprocess.TimeoutExpired:
                if self.forwarded is None and restart_when():
                    _stop(child)
                    # Until the next start, a signal raises `Terminated` rather
                    # than being sent to a process that has already exited.
                    self._child = None
                    return None

    def _start(
        self, command: Sequence[str], env: Mapping[str, str], cwd: Path | None
    ) -> subprocess.Popen:
        signal.signal(signal.SIGINT, lambda _number, _frame: None)
        self._child = subprocess.Popen(list(command), env=dict(env), cwd=cwd)  # noqa: S603 — the caller's command
        return self._child


def _status(code: int) -> int:
    """A command's status as a shell reports it: 128+N for signal N."""
    return 128 - code if code < 0 else code


def _stop(child: subprocess.Popen) -> None:
    """SIGTERM, then SIGKILL after `TIMEOUT_GRACE_SECONDS`; returns once it has exited."""
    child.terminate()
    try:
        child.wait(timeout=TIMEOUT_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
