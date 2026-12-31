"""Run one staged commit's local checks: ``python -m …merge_checks_runner <run dir>``.

Started by `merge_checks_run.CheckRun.start` in a session of its own. It cuts a
prepared throwaway checkout of the commit, runs each check that covers the
change under the machine's capacity ledger, and records every step as it
happens. It decides nothing about the merge.

A check that ran and failed is a verdict on the change, except once: one that
stopped on a time limit, or failed while the host was at its limit, runs a second
time, and that run is the verdict. The second goes to the back of the capacity
line, so it starts when the host has room. Everything else that can
go wrong here (the checkout, an install, a capacity line that stalled) judged
nothing, and ends the run as lost with the reason.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import FrameType

from loregarden.config import settings
from loregarden.db.session import engine
from loregarden.models.domain import Workspace
from loregarden.services.capacity.host_pressure import sample_host
from loregarden.services.instance_launch_env import child_environment, deactivating_prefix
from loregarden.services.merge_checks_config import MergeCheck, MergeChecksInvalid, changed_files
from loregarden.services.merge_checks_run import (
    CheckRecord,
    CheckRun,
    CheckState,
    RunPhase,
    RunReport,
    RunRequest,
)
from loregarden.services.tree_preparation import throwaway_tree
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

CAPACITY_SCRIPT = Path(".lefthook/scripts/capacity-run.sh")
#: What `loregarden capacity run --run-timeout` exits with when it stops a command,
#: and what a suite's own ``timeout`` exits with.
_TIMED_OUT = 124
#: A shell's exit status for a command that died of SIGKILL or SIGTERM. Nothing here
#: sends a check either before it has ended, so the machine did (`classify_end`).
_KILLED = (128 + signal.SIGKILL, 128 + signal.SIGTERM)
#: How often a check in line for capacity is looked at, to say when it starts.
_POLL_SECONDS = 1.0
_STOP_SECONDS = 20.0
#: Leaves a mark that the command itself began, so its exit code can be told
#: from one the capacity wrapper gave without ever running it.
_MARK_STARTED = 'touch "$1" && shift && exec "$@"'
#: The git variables that point a command at another repository's checkout.
_GIT_LOCATION = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


class NothingJudged(RuntimeError):
    """The checks could not be run, which says nothing about the change."""


class _Progress:
    """The run's report, written out on every change."""

    def __init__(self, run: CheckRun, request: RunRequest) -> None:
        self._run = run
        self.report = RunReport(
            checks=[
                CheckRecord(name=check.name, log=f"check-{number}.log")
                for number, check in enumerate(request.checks)
            ]
        )

    def phase(self, phase: RunPhase, error: str = "") -> None:
        self.report.phase = phase
        self.report.error = error
        self._run.write_report(self.report)

    def check(self, record: CheckRecord, state: CheckState, detail: str = "") -> None:
        record.state = state
        record.detail = detail
        self._run.write_report(self.report)


def _workspace(slug: str) -> Workspace:
    with Session(engine) as session:
        workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
        if workspace is None:
            raise NothingJudged(f"no workspace is registered as {slug}")
        session.expunge(workspace)
        return workspace


def _clean_environment() -> list[str]:
    """An ``env`` prefix that keeps this server's own settings out of a repository's tests.

    A suite that read ``LOREGARDEN_DATABASE_URL`` would open the live database.
    The capacity ledger's variables stay: they are how a check sizes its workers.
    """
    ours = [
        name
        for name in os.environ
        if name.startswith("LOREGARDEN_") and not name.startswith("LOREGARDEN_CAPACITY")
    ]
    env, *virtualenv = deactivating_prefix()
    return [env, *(part for name in (*_GIT_LOCATION, *ours) for part in ("-u", name)), *virtualenv]


def _command(check: MergeCheck, request: RunRequest, tree: Path, started: Path) -> list[str]:
    places = {
        "{base}": request.base_sha,
        "{worktree}": str(tree),
        "{loregarden}": str(settings.repo_root),
    }
    command = list(check.command)
    for name, value in places.items():
        command = [part.replace(name, value) for part in command]
    return [
        "bash",
        str(settings.repo_root / CAPACITY_SCRIPT),
        f"merge check: {check.name}",
        "--footprint",
        check.footprint.value,
        "--workspace",
        request.workspace_slug,
        "--run-timeout",
        str(check.timeout_minutes * 60),
        "--",
        # After the wrapper, not before it: `uv run` inside it activates
        # loregarden's own virtualenv, and a bare `pytest` would then test
        # whatever that has installed instead of this checkout.
        *_clean_environment(),
        "bash",
        "-c",
        _MARK_STARTED,
        "merge-check",
        str(started),
        *command,
    ]


def _run_check(
    check: MergeCheck,
    record: CheckRecord,
    progress: _Progress,
    request: RunRequest,
    tree: Path,
    run: CheckRun,
) -> None:
    cwd = tree / check.cwd
    if not cwd.is_dir():
        progress.check(record, CheckState.FAILED, f"{check.cwd} is not a directory in this commit")
        return
    code = _attempt(check, record, progress, request, tree, run)
    first = ""
    if doubt := _doubt(code, check):
        first = f"; its first run: {doubt} ({record.log})"
        logger.warning("%s runs once more: %s", check.name, doubt)
        record.log = f"again-{record.log}"
        code = _attempt(check, record, progress, request, tree, run)
    if code == 0:
        progress.check(record, CheckState.PASSED, first.removeprefix("; "))
    else:
        progress.check(record, CheckState.FAILED, _ending(code, check) + first)


def _ending(code: int, check: MergeCheck) -> str:
    if code == _TIMED_OUT:
        return f"stopped by its time limit ({check.timeout_minutes} minutes, or the suite's own)"
    return f"exit {code}"


def _doubt(code: int, check: MergeCheck) -> str:
    """Why a check that ended ``code`` may say nothing about the change; "" when it does."""
    if code == 0:
        return ""
    if code == _TIMED_OUT:
        return "a time limit stopped it"
    reading = sample_host()
    if reading.at_limit:
        return f"{_ending(code, check)} while the host was at its limit ({reading.describe()})"
    return ""


def _attempt(
    check: MergeCheck,
    record: CheckRecord,
    progress: _Progress,
    request: RunRequest,
    tree: Path,
    run: CheckRun,
) -> int:
    """Run ``check`` once; its exit code. Raises `NothingJudged` when it gave none."""
    cwd = tree / check.cwd
    started = run.path / f"{record.log}.started"
    progress.check(record, CheckState.QUEUED)
    with (run.path / record.log).open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - argv from the repository's committed config
            _command(check, request, tree, started),
            cwd=cwd,
            env=child_environment(cwd),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            code = _wait(process, started, record, progress)
        finally:
            _end(process)
    if not started.exists():
        raise NothingJudged(
            f"{check.name} never started (exit {code}): {run.tail(record.log)[-600:].strip()}"
        )
    if code in _KILLED:
        raise NothingJudged(f"{check.name} was killed by the machine (exit {code})")
    return code


def _wait(
    process: subprocess.Popen[bytes], started: Path, record: CheckRecord, progress: _Progress
) -> int:
    while True:
        try:
            return process.wait(timeout=_POLL_SECONDS)
        except subprocess.TimeoutExpired:  # silent-ok: still running, so look again
            if record.state is CheckState.QUEUED and started.exists():
                progress.check(record, CheckState.RUNNING)


def _end(process: subprocess.Popen[bytes]) -> None:
    """Leave nothing of a check running, however it ended.

    The wrapper stops only the command it started, so a suite that hung, or a
    server a test left behind, would keep using capacity the ledger has given
    away. The check leads its own process group, and the group is what is stopped.
    """
    deadline = time.monotonic() + _STOP_SECONDS
    running = _signal_group(process.pid, signal.SIGTERM)
    while running and time.monotonic() < deadline:
        process.poll()  # reaps the leader, which holds the group open until then
        time.sleep(_POLL_SECONDS / 10)
        running = _signal_group(process.pid, 0)
    if running:
        logger.warning("check group %s ignored SIGTERM; killing it", process.pid)
        _signal_group(process.pid, signal.SIGKILL)
    process.wait()


def _signal_group(group: int, signum: int) -> bool:
    """Signal every process in ``group``; False when none is left."""
    try:
        os.killpg(group, signum)
    except (ProcessLookupError, PermissionError):
        # silent-ok: an empty group is the answer; macOS answers EPERM for one of zombies only
        return False
    return True


def _skip_uncovered(
    request: RunRequest, progress: _Progress
) -> list[tuple[MergeCheck, CheckRecord]]:
    """The checks this change needs; the others are recorded as skipped."""
    changed = changed_files(request.repo_root, request.base_sha, request.sha)
    due = []
    for check, record in zip(request.checks, progress.report.checks, strict=True):
        if check.covers(changed):
            due.append((check, record))
        else:
            progress.check(record, CheckState.SKIPPED, "nothing it covers changed")
    return due


def _run_due(run: CheckRun, request: RunRequest, progress: _Progress) -> None:
    due = _skip_uncovered(request, progress)
    if not due:
        return
    with throwaway_tree(
        request.repo_root,
        request.sha,
        prefix="loregarden-merge-checks-",
        workspace=_workspace(request.workspace_slug),
    ) as cut:
        if cut.path is None:
            raise NothingJudged(f"no checkout of {request.sha[:12]}: {cut.refusal}")
        if cut.environment is not None and not cut.environment.ok:
            raise NothingJudged(
                f"its dependencies did not install: {cut.environment.describe_failure()}"
            )
        progress.phase(RunPhase.CHECKING)
        for check, record in due:
            _run_check(check, record, progress, request, cut.path, run)
            if record.state is CheckState.FAILED:
                return


def run_checks(run: CheckRun) -> None:
    run.record_process(os.getpid())
    request = run.request()
    progress = _Progress(run, request)
    progress.phase(RunPhase.PREPARING)
    try:
        _run_due(run, request, progress)
    except (NothingJudged, MergeChecksInvalid) as exc:
        logger.warning("merge checks for %s judged nothing: %s", request.sha[:12], exc)
        progress.phase(RunPhase.LOST, str(exc))
        return
    progress.phase(RunPhase.FINISHED)


def _stop(signum: int, _frame: FrameType | None) -> None:
    # Raised, not exited at once: the checkout's own cleanup has to run.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _stop)
    run_checks(CheckRun(Path(sys.argv[1])))
