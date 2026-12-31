"""A repository that declares its own checks lands on them, run here, whatever GitHub says.

git and the runner are real: the checks are commands in a real throwaway
checkout. The capacity wrapper is a stub that runs what it is given, and the
runner is called in place of being spawned, except in the test about spawning.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    MergeQueueState,
    MergeQueueStopReason,
    MergeQueueWait,
    ProcessState,
)
from loregarden.services import merge_checks_run, merge_checks_runner, merge_queue_requests
from loregarden.services.capacity.host_pressure import HostReading
from loregarden.services.merge_checks_config import CONFIG_FILE
from loregarden.services.merge_checks_run import CheckRun, RunPhase, stop_superseded
from tests.test_merge_queue_loop import (  # noqa: F401 - fixtures
    ENTRY_BRANCH,
    _check,
    _cycle,
    commit_file,
    entry_fixture,
    git,
    github_fixture,
    origin_fixture,
    repo_fixture,
    session_fixture,
    workspace_fixture,
)

PASSES_THROUGH = """#!/usr/bin/env bash
while [ "$1" != "--" ]; do shift; done
shift
exec "$@"
"""
STALLED = "#!/usr/bin/env bash\necho 'still queued; the line stopped moving'\nexit 75\n"


@pytest.fixture(name="capacity", autouse=True)
def capacity_fixture(tmp_path: Path):
    script = tmp_path / "capacity-run.sh"
    script.write_text(PASSES_THROUGH)
    with (
        mock.patch.object(merge_checks_runner, "CAPACITY_SCRIPT", script),
        mock.patch.object(merge_checks_run, "runs_root", return_value=tmp_path / "runs"),
    ):
        yield script


@pytest.fixture(name="spawned", autouse=True)
def spawned_fixture(workspace):
    """Runs asked for, held until the test runs them: `for run in spawned: run_checks(run)`."""
    runs: list[CheckRun] = []

    def record(run: CheckRun, request) -> None:
        run.path.mkdir(parents=True)
        (run.path / "request.json").write_text(request.model_dump_json())
        runs.append(run)

    with (
        mock.patch.object(CheckRun, "start", autospec=True, side_effect=record),
        mock.patch.object(CheckRun, "_alive", return_value=True),
        mock.patch.object(merge_checks_runner, "_workspace", return_value=workspace),
    ):
        yield runs


def _declare(repo: Path, text: str) -> None:
    """Commit the declaration on main, so the staged commit carries it."""
    (repo / CONFIG_FILE).parent.mkdir(exist_ok=True)
    commit_file(repo, "main", CONFIG_FILE, text)
    git(repo, "push", "-q", "origin", "main")


def _shell(name: str, script: str, extra: str = "") -> str:
    return f"  - name: {name}\n    command: [bash, -c, '{script}']\n{extra}"


def _cycle_twice(session, workspace, github, entry) -> None:
    """Stage, then the first look at the checks, which starts the run."""
    _cycle(session, workspace, github)
    session.refresh(entry)
    github.checks[entry.staged_sha] = [_check("Godot", "FAILURE")]
    _cycle(session, workspace, github)
    session.refresh(entry)


def test_passing_local_checks_land_a_commit_github_failed(
    session, workspace, repo, github, entry, spawned
):
    _declare(repo, "checks:\n" + _shell("Suite", "test -f feature.txt"))
    _cycle_twice(session, workspace, github, entry)

    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is MergeQueueWait.CHECKS_RUNNING
    assert "not by GitHub; preparing the checkout" in entry.detail

    [run] = spawned
    merge_checks_runner.run_checks(run)
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED, entry.detail
    assert [(c["name"], c["outcome"]) for c in entry.checks()] == [("Suite", "passing")]


def test_a_failing_local_check_stops_the_entry_with_its_log(
    session, workspace, repo, github, entry, spawned
):
    _declare(
        repo,
        "checks:\n" + _shell("Broken", "echo the reason; exit 3") + _shell("Later", "touch ran"),
    )
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert entry.stop_reason is MergeQueueStopReason.CHECKS_FAILED
    assert "Broken" in entry.detail
    assert "exit 3" in entry.log_tail and "the reason" in entry.log_tail
    assert github.merges == []


def test_a_check_that_never_started_blames_the_machine_not_the_change(
    session, workspace, repo, github, entry, spawned, capacity
):
    """Exit 75 from the capacity line is not exit 75 from the suite."""
    capacity.write_text(STALLED)
    _declare(repo, "checks:\n" + _shell("Suite", "true"))
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    entry.auto_retries = 2
    session.add(entry)
    session.commit()
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TIMED_OUT
    assert entry.stop_reason is MergeQueueStopReason.CHECKS_TIMED_OUT
    assert "judged nothing" in entry.detail and "the line stopped moving" in entry.detail


def test_a_lost_run_is_tried_again_on_a_new_staging(
    session, workspace, repo, github, entry, spawned, capacity
):
    capacity.write_text(STALLED)
    _declare(repo, "checks:\n" + _shell("Suite", "true"))
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED
    assert entry.auto_retries == 1


def test_a_long_local_run_is_not_timed_out_by_githubs_limit(
    session, workspace, repo, github, entry, spawned
):
    _declare(repo, "checks:\n" + _shell("Suite", "true"))
    _cycle_twice(session, workspace, github, entry)
    with mock.patch("loregarden.config.settings.merge_queue_check_timeout_seconds", 0):
        _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING


def test_a_check_the_change_does_not_reach_is_skipped(
    session, workspace, repo, github, entry, spawned
):
    _declare(
        repo,
        "checks:\n"
        + _shell("Reached", "true")
        + _shell("Elsewhere", "exit 1", '    paths: ["docs/*"]\n'),
    )
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.MERGED, entry.detail
    assert [c["outcome"] for c in entry.checks()] == ["passing", "skipped"]


def test_an_unusable_declaration_stops_the_entry_rather_than_asking_github(
    session, workspace, repo, github, entry, spawned
):
    github.pass_everything = True
    _declare(repo, "checks: nonsense\n")
    _cycle_twice(session, workspace, github, entry)
    assert entry.state is MergeQueueState.FAILED
    assert entry.stop_reason is MergeQueueStopReason.NO_CHECKS_TO_VERIFY
    assert f"{CONFIG_FILE} cannot be used" in entry.detail
    assert spawned == []


def test_a_head_the_queue_did_not_push_is_never_run(
    session, workspace, repo, github, entry, spawned
):
    _declare(repo, "checks:\n" + _shell("Suite", "true"))
    _cycle(session, workspace, github)
    pushed = commit_file(repo, ENTRY_BRANCH, "other.txt", "someone else's\n")
    git(repo, "push", "-q", "-f", "origin", f"{pushed}:refs/heads/publish/{ENTRY_BRANCH}")
    _cycle(session, workspace, github)
    assert spawned == []


def test_reading_an_entry_shows_local_checks_and_starts_nothing(
    session, workspace, repo, github, entry, spawned
):
    _declare(repo, "checks:\n" + _shell("Suite", "true"))
    _cycle(session, workspace, github)
    detail = merge_queue_requests.entry_detail(session, entry.id, github=github)
    assert [check.name for check in detail.checks] == ["Suite"]
    assert spawned == []


def test_a_check_does_not_see_the_servers_own_settings(
    session, workspace, repo, github, entry, spawned
):
    _declare(
        repo,
        "checks:\n" + _shell("Clean", 'test -z "$LOREGARDEN_DATABASE_URL$GIT_DIR"'),
    )
    _cycle_twice(session, workspace, github, entry)
    with mock.patch.dict(os.environ, {"LOREGARDEN_DATABASE_URL": "sqlite:///live.db"}):
        merge_checks_runner.run_checks(spawned[0])
    assert spawned[0].report().phase is RunPhase.FINISHED
    assert spawned[0].report().checks[0].state.value == "passed"


def test_a_check_does_not_inherit_the_virtualenv_the_wrapper_activates(
    session, workspace, repo, github, entry, spawned, capacity
):
    """`uv run` in the real wrapper activates loregarden's own; a bare `pytest` would use it."""
    ours = Path(sys.prefix) / "bin"
    capacity.write_text(
        PASSES_THROUGH.replace(
            "exec", f'export VIRTUAL_ENV="{sys.prefix}" PATH="{ours}:$PATH"\nexec'
        )
    )
    _declare(repo, "checks:\n" + _shell("Env", 'echo "venv=$VIRTUAL_ENV."; echo "path=$PATH"'))
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    log = spawned[0].tail("check-0.log")
    assert "venv=." in log
    assert str(ours) not in log


def test_nothing_a_check_started_outlives_it(
    session, workspace, repo, github, entry, spawned, tmp_path
):
    left = tmp_path / "left.pid"
    _declare(repo, "checks:\n" + _shell("Leaves", f"sleep 300 & echo $! > {left}"))
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    assert spawned[0].report().checks[0].state.value == "passed"
    pid = int(left.read_text())
    assert merge_checks_run.identify(pid).state is ProcessState.GONE


def test_a_check_the_machine_killed_is_not_a_verdict(
    session, workspace, repo, github, entry, spawned
):
    _declare(repo, "checks:\n" + _shell("Killed", "exit 137"))
    _cycle_twice(session, workspace, github, entry)
    merge_checks_runner.run_checks(spawned[0])
    assert spawned[0].report().phase is RunPhase.LOST
    assert "killed by the machine" in spawned[0].report().error


_FULL = HostReading(memory_available_pct=60.0, load_per_cpu=16.3, cpu_busy_fraction=1.0)
_ROOMY = HostReading(memory_available_pct=60.0, load_per_cpu=1.0, cpu_busy_fraction=0.2)


@pytest.mark.parametrize(
    ("first", "second", "host", "runs", "state"),
    [
        (124, 0, _ROOMY, 2, "passed"),
        (124, 124, _ROOMY, 2, "failed"),
        (3, 0, _FULL, 2, "passed"),
        (3, 3, _FULL, 2, "failed"),
        (3, 0, _ROOMY, 1, "failed"),
    ],
)
def test_a_red_that_may_be_the_machines_is_run_once_more_before_it_counts(
    session, workspace, repo, github, entry, spawned, tmp_path, first, second, host, runs, state
):
    """blobert's Godot suite was cut off while passing, and an agent was sent to fix it."""
    count = tmp_path / "count"
    count.write_text("")
    script = (
        f"echo x >> {count}; echo run $(wc -l < {count}); "
        f"if [ $(wc -l < {count}) -eq 1 ]; then exit {first}; else exit {second}; fi"
    )
    _declare(repo, "checks:\n" + _shell("Suite", script))
    _cycle_twice(session, workspace, github, entry)
    with mock.patch.object(merge_checks_runner, "sample_host", return_value=host):
        merge_checks_runner.run_checks(spawned[0])

    report = spawned[0].report()
    [check] = report.checks
    assert report.phase is RunPhase.FINISHED
    assert (len(count.read_text().split()), check.state.value) == (runs, state)
    assert ("its first run" in f"; {check.detail}") == (runs == 2)
    assert f"run {runs}".split() == spawned[0].tail(check.log).split(), "the log of the verdict"


@pytest.fixture(name="sleeper")
def sleeper_fixture(tmp_path: Path):
    """A run whose process is a real one that is still going."""
    run = CheckRun.of("ws", "a" * 40)
    run.path.mkdir(parents=True)
    (run.path / "request.json").write_text(
        merge_checks_run.RunRequest(
            workspace_slug="ws", repo_root=tmp_path, sha="a" * 40, base_sha="b" * 40, checks=[]
        ).model_dump_json()
    )
    process = subprocess.Popen(["sleep", "60"], start_new_session=True)
    stamp = merge_checks_run.identify(process.pid).stamp
    (run.path / "process.json").write_text(
        merge_checks_run._Process(pid=process.pid, stamp=stamp).model_dump_json()
    )
    yield run, process
    process.kill()
    process.wait()


class TestARealProcess:
    @pytest.fixture(name="spawned", autouse=True)
    def spawned_fixture(self):
        """The module's stand-ins off: these read the process itself."""

    def test_a_superseded_run_is_stopped_and_the_kept_one_is_not(self, sleeper):
        run, process = sleeper
        stop_superseded("ws", keep=run.path.name)
        assert process.poll() is None
        stop_superseded("ws", keep="")
        assert process.wait(timeout=10) == -signal.SIGTERM

    def test_a_runner_that_died_is_lost_and_not_still_running(self, sleeper):
        run, process = sleeper
        assert run.report().phase is RunPhase.PREPARING
        process.kill()
        process.wait()
        report = run.report()
        assert report.phase is RunPhase.LOST
        assert "ended with no result" in report.error

    def test_a_server_that_dies_starting_a_run_leaves_nothing_the_queue_trips_on(self, tmp_path):
        run = CheckRun.of("ws", "c" * 40)
        request = merge_checks_run.RunRequest(
            workspace_slug="ws", repo_root=tmp_path, sha="c" * 40, base_sha="b" * 40, checks=[]
        )
        with (
            mock.patch.object(merge_checks_run, "_write", side_effect=OSError("disk full")),
            pytest.raises(OSError, match="disk full"),
        ):
            run.start(request)
        assert not run.exists

        with (
            mock.patch.object(merge_checks_run.subprocess, "Popen", side_effect=OSError("no fork")),
            pytest.raises(OSError, match="no fork"),
        ):
            run.start(request)
        assert run.report().phase is RunPhase.PREPARING
        old = time.time() - merge_checks_run.START_GRACE_SECONDS - 1
        os.utime(run.path, (old, old))
        assert run.report().phase is RunPhase.LOST

    def test_an_old_finished_run_is_removed(self, sleeper):
        run, process = sleeper
        process.kill()
        process.wait()
        old = time.time() - merge_checks_run.KEEP_SECONDS - 60
        os.utime(run.path, (old, old))
        stop_superseded("ws", keep="")
        assert not run.path.exists()
