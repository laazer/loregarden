"""Is this workspace's test suite getting slower, and where? The Metrics page's one read.

Computed from what is already recorded, nothing new is stored:

* **Merge queue check time**: each landed entry's ``testing_started_at`` to the
  moment it landed (``state_changed_at``). The queue waits there on CI's full
  suite for the staged tree, so this is the suite's wall time as a landing
  feels it, per workspace, for as long as the table holds rows.
* **Pre-push test time**: the lines ``push_run_log.py`` keeps in the git common
  directory of the workspace's repository (30 days of them), one per push that
  ran tests: elapsed seconds, and, from runs recorded after per-file times were
  added, the test count and each file's test seconds.

Days are UTC. "Recent" is the last `COMPARE_DAYS` days and "previous" the
`COMPARE_DAYS` before them, so a regression reads as two medians side by side.
"""

from __future__ import annotations

import logging
import statistics
import subprocess
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain import MergeQueueEntry, MergeQueueState, Workspace
from loregarden.models.domain.enums import comparable_utc
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The file `.lefthook/scripts/push_run_log.py` writes (its `LOG`).
PUSH_RUN_LOG = "loregarden-push-runs.jsonl"
#: How long `push_run_log.py` keeps a line (its `KEEP_DAYS`); the page says so.
PUSH_RUN_KEEP_DAYS = 30
#: The two windows a regression is read across.
COMPARE_DAYS = 7
#: Rows in the slowest-files table.
SLOWEST_FILES_SHOWN = 25
GIT_TIMEOUT_SECONDS = 10
WINDOWS = (14, 30, 90)

_ENDED_UNLANDED = (MergeQueueState.FAILED, MergeQueueState.TIMED_OUT)


class SourceState(StrEnum):
    """Whether a series could be read. ``MISSING`` is legitimately empty; ``UNREADABLE`` failed."""

    OK = "ok"
    MISSING = "missing"
    UNREADABLE = "unreadable"


class PushRun(BaseModel):
    """One line of `push_run_log.py`'s log. Fields it added later are optional."""

    at: float
    elapsed: float
    budget: int | None = None
    exit: int = 0
    files: int = 0
    full_suite_reason: str = ""
    #: Tests collected; absent on lines written before the count was recorded.
    tests: int | None = None
    #: ``[file, seconds]``, largest first; absent before per-file times were recorded.
    file_seconds: list[tuple[str, float]] | None = None

    @property
    def ended(self) -> datetime:
        return datetime.fromtimestamp(self.at, tz=UTC)

    @property
    def ran_tests(self) -> bool:
        """A skipped push records 0 files and no full-suite fallback."""
        return bool(self.files) or bool(self.full_suite_reason)


class DailyTiming(BaseModel):
    day: date
    #: Runs (or landings) that finished that day.
    runs: int
    #: Median seconds of those that count toward the timing; None when none do.
    median_seconds: float | None
    #: Runs that failed, or queue entries that ended without landing.
    failed: int
    #: Median tests collected per run; None where no run recorded a count.
    median_tests: float | None = None


class TimingSeries(BaseModel):
    source: SourceState
    #: Why the series is missing or unreadable, or what was skipped reading it; "" when nothing.
    detail: str
    days: list[DailyTiming]
    runs: int
    failed: int
    recent_median_seconds: float | None
    previous_median_seconds: float | None


class FileTiming(BaseModel):
    #: As pytest names it, relative to the directory it ran in (``tests/test_x.py``).
    file: str
    runs: int
    recent_median_seconds: float | None
    previous_median_seconds: float | None
    max_seconds: float


class WorkspaceMetrics(BaseModel):
    workspace_slug: str
    window_days: int
    compare_days: int
    generated_at: datetime
    merge_queue: TimingSeries
    pre_push: TimingSeries
    push_budget_seconds: int | None
    push_log_keep_days: int
    #: Runs in the window that recorded per-file times; 0 explains an empty table.
    file_timed_runs: int
    slowest_files: list[FileTiming]


def _median(values: Iterable[float]) -> float | None:
    values = list(values)
    return round(statistics.median(values), 1) if values else None


def _compare(
    timed: list[tuple[datetime, float]], now: datetime
) -> tuple[float | None, float | None]:
    recent_start = now - timedelta(days=COMPARE_DAYS)
    previous_start = recent_start - timedelta(days=COMPARE_DAYS)
    recent = [seconds for at, seconds in timed if at >= recent_start]
    previous = [seconds for at, seconds in timed if previous_start <= at < recent_start]
    return _median(recent), _median(previous)


def merge_queue_series(
    session: Session, workspace: Workspace, since: datetime, now: datetime
) -> TimingSeries:
    rows = session.exec(
        select(MergeQueueEntry).where(
            MergeQueueEntry.workspace_id == workspace.id,
            col(MergeQueueEntry.state).in_([MergeQueueState.MERGED, *_ENDED_UNLANDED]),
            MergeQueueEntry.state_changed_at >= since,
        )
    ).all()
    by_day: dict[date, list[MergeQueueEntry]] = defaultdict(list)
    timed: list[tuple[datetime, float]] = []
    for entry in rows:
        ended = comparable_utc(entry.state_changed_at)
        by_day[ended.date()].append(entry)
        if entry.state == MergeQueueState.MERGED and entry.testing_started_at is not None:
            seconds = (ended - comparable_utc(entry.testing_started_at)).total_seconds()
            if seconds >= 0:
                timed.append((ended, seconds))
    timed_by_day: dict[date, list[float]] = defaultdict(list)
    for at, seconds in timed:
        timed_by_day[at.date()].append(seconds)
    days = [
        DailyTiming(
            day=day,
            runs=len(entries),
            median_seconds=_median(timed_by_day[day]),
            failed=sum(1 for entry in entries if entry.state in _ENDED_UNLANDED),
        )
        for day, entries in sorted(by_day.items())
    ]
    recent, previous = _compare(timed, now)
    return TimingSeries(
        source=SourceState.OK,
        detail="",
        days=days,
        runs=len(rows),
        failed=sum(day.failed for day in days),
        recent_median_seconds=recent,
        previous_median_seconds=previous,
    )


def _push_log_path(workspace: Workspace) -> tuple[Path | None, str]:
    """The workspace's push run log, or None and why git could not name it."""
    root = resolve_workspace_root(workspace)
    try:
        proc = run_git(
            ["rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"could not run git in {root}: {exc}"
    answer = (proc.stdout or "").strip()
    if proc.returncode != 0 or not answer:
        detail = (proc.stderr or "").strip() or f"git rev-parse exited {proc.returncode}"
        return None, f"{root} is not a readable git repository: {detail}"
    common = Path(answer)
    return (common if common.is_absolute() else root / common) / PUSH_RUN_LOG, ""


def read_push_log(workspace: Workspace) -> tuple[SourceState, str, list[PushRun]]:
    path, why = _push_log_path(workspace)
    if path is None:
        logger.warning("workspace metrics: no push run log for %s: %s", workspace.slug, why)
        return SourceState.UNREADABLE, why, []
    if not path.exists():
        return (
            SourceState.MISSING,
            f"No push has recorded a test run in {path.parent} yet. "
            "The pre-push hook's server-tests.sh writes one line per push that runs tests.",
            [],
        )
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("workspace metrics: cannot read %s: %s", path, exc)
        return SourceState.UNREADABLE, f"could not read {path}: {exc}", []
    runs: list[PushRun] = []
    bad = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            runs.append(PushRun.model_validate_json(line))
        except ValidationError:
            bad += 1
    detail = ""
    if bad:
        detail = f"{bad} line(s) of {path} could not be read and are left out."
        logger.warning("workspace metrics: %s", detail)
    return SourceState.OK, detail, runs


def pre_push_series(
    state: SourceState, detail: str, log: list[PushRun], since: datetime, now: datetime
) -> TimingSeries:
    runs = [run for run in log if run.ended >= since and run.ran_tests]
    by_day: dict[date, list[PushRun]] = defaultdict(list)
    for run in runs:
        by_day[run.ended.date()].append(run)
    days = [
        DailyTiming(
            day=day,
            runs=len(group),
            median_seconds=_median(run.elapsed for run in group),
            failed=sum(1 for run in group if run.exit),
            median_tests=_median(run.tests for run in group if run.tests is not None),
        )
        for day, group in sorted(by_day.items())
    ]
    recent, previous = _compare([(run.ended, run.elapsed) for run in runs], now)
    return TimingSeries(
        source=state,
        detail=detail,
        days=days,
        runs=len(runs),
        failed=sum(day.failed for day in days),
        recent_median_seconds=recent,
        previous_median_seconds=previous,
    )


def slowest_files(
    log: list[PushRun], since: datetime, now: datetime
) -> tuple[int, list[FileTiming]]:
    """Per file, its test seconds across the runs that recorded it, slowest recent first."""
    per_file: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    timed_runs = 0
    for run in log:
        if run.ended < since or run.file_seconds is None:
            continue
        timed_runs += 1
        for name, seconds in run.file_seconds:
            per_file[name].append((run.ended, seconds))
    rows = []
    for name, timed in per_file.items():
        recent, previous = _compare(timed, now)
        rows.append(
            FileTiming(
                file=name,
                runs=len(timed),
                recent_median_seconds=recent,
                previous_median_seconds=previous,
                max_seconds=round(max(seconds for _, seconds in timed), 1),
            )
        )
    rows.sort(key=lambda row: (row.recent_median_seconds or 0.0, row.max_seconds), reverse=True)
    return timed_runs, rows[:SLOWEST_FILES_SHOWN]


def workspace_metrics(
    session: Session, workspace: Workspace, window_days: int, now: datetime
) -> WorkspaceMetrics:
    since = now - timedelta(days=window_days)
    state, detail, log = read_push_log(workspace)
    budgets = [run.budget for run in log if run.budget is not None]
    timed_runs, files = slowest_files(log, since, now)
    return WorkspaceMetrics(
        workspace_slug=workspace.slug,
        window_days=window_days,
        compare_days=COMPARE_DAYS,
        generated_at=now,
        merge_queue=merge_queue_series(session, workspace, since, now),
        pre_push=pre_push_series(state, detail, log, since, now),
        push_budget_seconds=budgets[-1] if budgets else None,
        push_log_keep_days=PUSH_RUN_KEEP_DAYS,
        file_timed_runs=timed_runs,
        slowest_files=files,
    )
