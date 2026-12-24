"""The workspace Metrics page's read: queue check time, pre-push time, slowest files."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from loregarden.models.domain import MergeQueueEntry, MergeQueueState, Workspace
from loregarden.services.workspace_metrics import (
    COMPARE_DAYS,
    PUSH_RUN_LOG,
    SourceState,
    workspace_metrics,
)
from sqlmodel import Session

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_SCRUBBED_ENV = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=_SCRUBBED_ENV)
    return tmp_path


@pytest.fixture(name="workspace")
def workspace_fixture(session: Session, repo: Path) -> Workspace:
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _landing(
    workspace: Workspace,
    position: int,
    *,
    ended: datetime,
    checked_seconds: float | None,
    state: MergeQueueState = MergeQueueState.MERGED,
) -> MergeQueueEntry:
    started = None if checked_seconds is None else ended - timedelta(seconds=checked_seconds)
    return MergeQueueEntry(
        workspace_id=workspace.id,
        pr_number=position,
        head_sha=f"sha{position}",
        position=position,
        state=state,
        testing_started_at=started,
        state_changed_at=ended,
    )


def _write_log(repo: Path, lines: list[dict | str]) -> Path:
    path = repo / ".git" / PUSH_RUN_LOG
    path.write_text(
        "".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines),
        encoding="utf-8",
    )
    return path


def _run(at: datetime, elapsed: int, **fields) -> dict:
    return {
        "at": at.timestamp(),
        "elapsed": elapsed,
        "budget": 300,
        "exit": 0,
        "files": 40,
        "full_suite_reason": "",
        "requested": False,
        **fields,
    }


def test_queue_check_time_is_landed_entries_testing_start_to_landing_per_day(session, workspace):
    recent = NOW - timedelta(days=1)
    previous = NOW - timedelta(days=COMPARE_DAYS + 1)
    session.add_all(
        [
            _landing(workspace, 1, ended=recent, checked_seconds=600),
            _landing(workspace, 2, ended=recent, checked_seconds=400),
            _landing(workspace, 3, ended=previous, checked_seconds=300),
            # Ended without landing: counted as failed, never timed.
            _landing(workspace, 4, ended=recent, checked_seconds=50, state=MergeQueueState.FAILED),
            # Still in flight and outside the window: neither shows.
            _landing(workspace, 5, ended=recent, checked_seconds=10, state=MergeQueueState.TESTING),
            _landing(workspace, 6, ended=NOW - timedelta(days=40), checked_seconds=999),
        ]
    )
    other = Workspace(slug="other", name="other", repo_path=str(workspace.repo_path))
    session.add(other)
    session.commit()
    session.add(_landing(other, 1, ended=recent, checked_seconds=5000))
    session.commit()

    queue = workspace_metrics(session, workspace, 30, NOW).merge_queue

    assert queue.source is SourceState.OK
    assert (queue.runs, queue.failed) == (4, 1)
    assert queue.recent_median_seconds == 500.0
    assert queue.previous_median_seconds == 300.0
    by_day = {day.day: day for day in queue.days}
    assert by_day[recent.date()].runs == 3 and by_day[recent.date()].failed == 1
    assert by_day[recent.date()].median_seconds == 500.0


def test_pre_push_time_reads_the_repos_push_log_and_leaves_out_skipped_pushes(
    session, workspace, repo
):
    _write_log(
        repo,
        [
            _run(NOW - timedelta(days=1), 100, tests=400, exit=1),
            _run(NOW - timedelta(days=1), 140, tests=420),
            # A skipped push: no files, no full-suite fallback.
            _run(NOW - timedelta(days=1), 0, files=0),
            # A full-suite run records no file count, and still ran tests.
            _run(NOW - timedelta(days=COMPARE_DAYS + 2), 60, files=0, full_suite_reason="gap"),
        ],
    )

    metrics = workspace_metrics(session, workspace, 30, NOW)

    push = metrics.pre_push
    assert push.source is SourceState.OK and push.detail == ""
    assert (push.runs, push.failed) == (3, 1)
    assert push.recent_median_seconds == 120.0
    assert push.previous_median_seconds == 60.0
    day = next(day for day in push.days if day.day == (NOW - timedelta(days=1)).date())
    assert (day.runs, day.median_seconds, day.median_tests) == (2, 120.0, 410.0)
    assert metrics.push_budget_seconds == 300


def test_no_push_log_is_missing_not_an_error(session, workspace):
    push = workspace_metrics(session, workspace, 30, NOW).pre_push
    assert push.source is SourceState.MISSING
    assert "No push has recorded" in push.detail
    assert push.days == []


def test_a_repo_git_cannot_read_is_unreadable_and_says_why(session, tmp_path):
    ws = Workspace(slug="nogit", name="nogit", repo_path=str(tmp_path / "not-a-repo"))
    (tmp_path / "not-a-repo").mkdir()
    session.add(ws)
    session.commit()
    push = workspace_metrics(session, ws, 30, NOW).pre_push
    assert push.source is SourceState.UNREADABLE
    assert "not a readable git repository" in push.detail


def test_unreadable_lines_are_counted_and_named_rather_than_dropped_quietly(
    session, workspace, repo
):
    _write_log(repo, ["{broken", _run(NOW - timedelta(hours=1), 90)])
    push = workspace_metrics(session, workspace, 30, NOW).pre_push
    assert push.runs == 1
    assert "1 line(s)" in push.detail


def test_slowest_files_compare_the_recent_week_with_the_one_before(session, workspace, repo):
    _write_log(
        repo,
        [
            _run(
                NOW - timedelta(days=1),
                100,
                file_seconds=[["tests/test_slow.py", 30.0], ["tests/test_fast.py", 2.0]],
            ),
            _run(NOW - timedelta(days=2), 100, file_seconds=[["tests/test_slow.py", 40.0]]),
            _run(
                NOW - timedelta(days=COMPARE_DAYS + 1),
                100,
                file_seconds=[["tests/test_slow.py", 10.0]],
            ),
            # Recorded before per-file times existed: not a timed run.
            _run(NOW - timedelta(days=3), 100),
        ],
    )

    metrics = workspace_metrics(session, workspace, 30, NOW)

    assert metrics.file_timed_runs == 3
    slow, fast = metrics.slowest_files
    assert slow.file == "tests/test_slow.py"
    assert (slow.runs, slow.recent_median_seconds, slow.previous_median_seconds) == (3, 35.0, 10.0)
    assert slow.max_seconds == 40.0
    assert (fast.file, fast.previous_median_seconds) == ("tests/test_fast.py", None)


def test_metrics_api_answers_per_workspace_and_refuses_an_unknown_window(client, isolated_db, repo):
    with Session(isolated_db) as session:
        session.add(Workspace(slug="dash", name="dash", repo_path=str(repo)))
        session.commit()
    ok = client.get("/api/workspaces/dash/metrics", params={"days": 14})
    assert ok.status_code == 200
    body = ok.json()
    assert body["window_days"] == 14 and body["pre_push"]["source"] == "missing"
    assert client.get("/api/workspaces/dash/metrics", params={"days": 7}).status_code == 422
    assert client.get("/api/workspaces/nope/metrics").status_code == 404
