"""One staged commit's local checks: the process running them, and what it has said.

A run is a directory, ``<data>/merge-checks/<workspace>/<sha>``, because the
process outlives the server that started it: the dev server reloads on every
landing, and a suite must not start over each time. The runner
(`merge_checks_runner`) writes ``report.json`` and one log per check; the queue
only reads them, and copies the outcome onto its entry.

A runner that is gone without finishing is `RunPhase.LOST`. It judged nothing,
so it is never reported as a check that failed.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain import ProcessState
from loregarden.services.ci_checks import LOG_TAIL_CHARS
from loregarden.services.disk_usage.store import data_dir
from loregarden.services.merge_checks_config import MergeCheck
from loregarden.services.process_identity import identify
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

RUNNER_MODULE = "loregarden.services.merge_checks_runner"
_REQUEST = "request.json"
_REPORT = "report.json"
_PROCESS = "process.json"
_STOPPING = "stopping"
_RUNNER_LOG = "runner.log"
#: How long a stopped runner has to remove its checkout before it is killed.
STOP_GRACE_SECONDS = 60
#: How long a run may exist before its process is on record. Both sides record it
#: at once, so only a server that died while starting one leaves it blank.
START_GRACE_SECONDS = 120
#: How long a finished run's logs are kept.
KEEP_SECONDS = 7 * 24 * 3600
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class RunPhase(StrEnum):
    PREPARING = "preparing"
    CHECKING = "checking"
    #: Every check it was going to run has a verdict.
    FINISHED = "finished"
    #: It ended without one; ``error`` says why.
    LOST = "lost"


class CheckState(StrEnum):
    WAITING = "waiting"
    #: In line for machine capacity.
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class RunRequest(BaseModel):
    """What a runner is asked to do; written once, before it starts."""

    workspace_slug: str
    repo_root: Path
    sha: str
    base_sha: str
    checks: list[MergeCheck]


class CheckRecord(BaseModel):
    name: str
    state: CheckState = CheckState.WAITING
    detail: str = ""
    #: The check's log file, inside the run's directory.
    log: str = ""


class RunReport(BaseModel):
    phase: RunPhase = RunPhase.PREPARING
    error: str = ""
    checks: list[CheckRecord] = Field(default_factory=list)


class _Process(BaseModel):
    pid: int
    #: The process's start time, so a reused pid is not mistaken for it. Empty
    #: when `ps` did not give it.
    stamp: str


def runs_root() -> Path:
    return data_dir() / "merge-checks"


def _write(path: Path, model: BaseModel) -> None:
    """Replace ``path`` in one step: a reader sees the old text or the new, never half."""
    scratch = path.with_suffix(f".{os.getpid()}.tmp")
    scratch.write_text(model.model_dump_json(), encoding="utf-8")
    scratch.replace(path)


class CheckRun:
    """One run's directory."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def of(cls, workspace_slug: str, sha: str) -> CheckRun:
        return cls(runs_root() / workspace_slug / sha)

    @property
    def exists(self) -> bool:
        return self.path.is_dir()

    def request(self) -> RunRequest:
        return RunRequest.model_validate_json((self.path / _REQUEST).read_text(encoding="utf-8"))

    def write_report(self, report: RunReport) -> None:
        _write(self.path / _REPORT, report)

    def _written_report(self) -> RunReport:
        path = self.path / _REPORT
        if path.exists():
            return RunReport.model_validate_json(path.read_text(encoding="utf-8"))
        return RunReport(checks=[CheckRecord(name=check.name) for check in self.request().checks])

    def _process(self) -> _Process | None:
        path = self.path / _PROCESS
        if not path.exists():
            return None
        return _Process.model_validate_json(path.read_text(encoding="utf-8"))

    def record_process(self, pid: int) -> None:
        _write(self.path / _PROCESS, _Process(pid=pid, stamp=identify(pid).stamp))

    def _alive(self) -> bool:
        process = self._process()
        if process is None:
            return time.time() - self.path.stat().st_mtime < START_GRACE_SECONDS
        reading = identify(process.pid)
        # A `ps` that could not answer has not said the runner is gone.
        if reading.state is ProcessState.UNKNOWN:
            return True
        return reading.state is ProcessState.ALIVE and process.stamp in ("", reading.stamp)

    def report(self) -> RunReport:
        """What the run has said, or that it is lost."""
        alive = self._alive()
        # Read after the probe: a runner that finished in between has written its verdict.
        report = self._written_report()
        if alive or report.phase in (RunPhase.FINISHED, RunPhase.LOST):
            return report
        tail = self.tail(_RUNNER_LOG)[-1000:].strip()
        return report.model_copy(
            update={
                "phase": RunPhase.LOST,
                "error": "the process running them ended with no result"
                + (f": {tail}" if tail else ""),
            }
        )

    def tail(self, name: str) -> str:
        path = self.path / name
        if not name or not path.exists():
            return ""
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - LOG_TAIL_CHARS))
            text = handle.read().decode("utf-8", errors="replace")
        return _ANSI.sub("", text)

    def start(self, request: RunRequest) -> None:
        """Start the runner in a session of its own, so a server restart leaves it running.

        The directory appears with its request already in it: one without would
        fail every later read, and the queue would never get past the entry.
        """
        draft = self.path.with_name(f".{self.path.name}")
        shutil.rmtree(draft, ignore_errors=True)
        draft.mkdir(parents=True)
        _write(draft / _REQUEST, request)
        draft.rename(self.path)
        with (self.path / _RUNNER_LOG).open("ab") as log:
            process = subprocess.Popen(  # noqa: S603 - our own module, no caller input
                [sys.executable, "-m", RUNNER_MODULE, str(self.path)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.record_process(process.pid)
        logger.info("merge checks for %s started (pid %s)", request.sha[:12], process.pid)

    def stop(self) -> bool:
        """Ask a live runner to stop, or kill one that was asked a while ago. True when live."""
        process = self._process()
        if process is None or not self._alive():
            return False
        asked = self.path / _STOPPING
        overdue = asked.exists() and time.time() - asked.stat().st_mtime > STOP_GRACE_SECONDS
        if asked.exists() and not overdue:
            return True
        asked.touch()
        try:
            os.killpg(process.pid, signal.SIGKILL if overdue else signal.SIGTERM)
        except ProcessLookupError:  # silent-ok: it exited after the probe, which is what was asked
            return False
        return True


def stop_superseded(workspace_slug: str, keep: str) -> None:
    """Stop every run of the workspace's but ``keep``'s, and drop the old ones' logs.

    An entry that failed, was withdrawn or staged again leaves a runner nobody
    is waiting for, holding capacity.
    """
    root = runs_root() / workspace_slug
    if not root.is_dir():
        return
    for path in root.iterdir():
        if path.name == keep or not path.is_dir():
            continue
        if CheckRun(path).stop():
            continue
        if time.time() - path.stat().st_mtime > KEEP_SECONDS:
            shutil.rmtree(path)
