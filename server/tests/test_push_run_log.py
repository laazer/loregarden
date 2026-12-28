"""Pre-push reports its time against a budget, and every full-suite run is counted."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

# The script travels with this module: a branch may change both, so the override a gate
# hands through (naming the PRIMARY checkout) would drive main's copy against this
# branch's assertions.
_SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
_LOG_SCRIPT = _SCRIPTS / "push_run_log.py"
_SCRUBBED_ENV = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
# push_run_finish reads these from its environment, so a run started under any of them
# (a `LOREGARDEN_FULL_TESTS=1` push grading itself) would otherwise colour its own result.
_UNSET_BY_DEFAULT = dict.fromkeys(
    (
        "LOREGARDEN_TESTS_BASE",
        "LOREGARDEN_FULL_TESTS",
        "LOREGARDEN_FILE_DURATIONS_FILE",
        "LOREGARDEN_TEST_COUNT_FILE",
    ),
    "",
)


def _load():
    spec = importlib.util.spec_from_file_location("push_run_log", _LOG_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


push_run_log = _load()
DAY = push_run_log.DAY


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=_SCRUBBED_ENV)
    return tmp_path


def _entry(elapsed: int, *, reason: str = "", requested: bool = False, budget: int = 300) -> dict:
    return {
        "elapsed": elapsed,
        "budget": budget,
        "exit": 0,
        "files": 40,
        "full_suite_reason": reason,
        "requested": requested,
    }


def test_the_report_counts_fallbacks_and_the_median_over_the_window():
    now = 100 * DAY
    entries = [
        {"at": now - 1, **_entry(100)},
        {
            "at": now - 2,
            **_entry(200, reason="server/tests/conftest.py changes how every test runs"),
        },
        {"at": now - 3, **_entry(400, reason="LOREGARDEN_FULL_TESTS is set", requested=True)},
        {"at": now - 8 * DAY, **_entry(9000, reason="old gap")},
    ]

    summary = push_run_log.summarize(entries, now, 7)

    assert summary["runs"] == 3
    assert summary["median_seconds"] == 200
    assert summary["over_budget"] == 1
    assert summary["full_suite_fallbacks"] == 1
    assert summary["full_suite_requested"] == 1
    assert summary["fallback_reasons"] == ["server/tests/conftest.py changes how every test runs"]


def test_no_runs_reports_no_median_rather_than_zero():
    summary = push_run_log.summarize([], 100 * DAY, 7)
    assert summary["runs"] == 0 and summary["median_seconds"] is None


def test_recording_appends_and_drops_lines_past_the_keep_window(repo: Path):
    now = 100 * DAY
    push_run_log.record(repo, _entry(1), now - (push_run_log.KEEP_DAYS + 1) * DAY)
    push_run_log.record(repo, _entry(2), now - DAY)
    log = push_run_log.record(repo, _entry(3), now)

    assert log.parent == repo / ".git"
    assert [entry["elapsed"] for entry in push_run_log._entries(log)] == [2, 3]


def test_the_cli_records_a_fallback_and_reports_it(repo: Path):
    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(_LOG_SCRIPT), *args, "--repo", str(repo)],
            capture_output=True,
            text=True,
            env=_SCRUBBED_ENV,
            check=True,
        )

    cli(
        "record", "--elapsed", "500", "--budget", "300", "--exit", "1", "--full-suite-reason", "gap"
    )
    cli("record", "--elapsed", "60", "--budget", "300", "--exit", "0", "--files", "12")

    report = cli("report").stdout
    assert "2 run(s)" in report and "median 280s" in report
    assert "1 over budget" in report and "1 full-suite fallback(s)" in report
    assert "fallback: gap" in report


def _push_run_finish_body() -> str:
    text = (_SCRIPTS / "server-tests.sh").read_text(encoding="utf-8")
    match = re.search(r"^push_run_finish\(\) \{\n.*?^\}\n", text, re.M | re.S)
    assert match, "server-tests.sh defines push_run_finish"
    return match.group(0)


def _finish(repo: Path, elapsed: int, **env: str) -> subprocess.CompletedProcess:
    """push_run_finish as server-tests.sh defines it, `elapsed` seconds into a run."""
    script = (
        _push_run_finish_body()
        + f'LEFTHOOK_SCRIPTS="{_SCRIPTS}"; ROOT="$REPO"; PUSH_BUDGET_SECONDS=300\n'
        + f'RAN_FILES=0; FULL_SUITE_REASON="$REASON"; RUN_STARTED=$((SECONDS - {elapsed}))\n'
        + "push_run_finish 0\n"
    )
    return subprocess.run(
        ["bash", "-euc", script],
        capture_output=True,
        text=True,
        env=_SCRUBBED_ENV | {"REPO": str(repo), "REASON": ""} | _UNSET_BY_DEFAULT | env,
        check=True,
    )


def test_server_tests_records_every_push_run_from_its_exit_trap():
    text = (_SCRIPTS / "server-tests.sh").read_text(encoding="utf-8")
    trap = next(line for line in text.splitlines() if line.startswith("trap "))
    assert 'push_run_finish "$rc"' in trap
    assert "FULL_SUITE_REASON=" in text and "RAN_FILES=" in text


def test_a_push_prints_its_time_against_the_budget(repo: Path):
    result = _finish(repo, 400, REASON="server/pyproject.toml is not Python")
    assert "took 400s of a 300s budget" in result.stdout
    assert "over budget by 100s" in result.stdout
    (entry,) = push_run_log._entries(repo / ".git" / push_run_log.LOG)
    assert entry["elapsed"] >= 400 and entry["budget"] == 300
    assert entry["full_suite_reason"] == "server/pyproject.toml is not Python"
    assert entry["requested"] is False


def test_a_full_run_asked_for_is_recorded_as_asked_for(repo: Path):
    _finish(repo, 5, REASON="LOREGARDEN_FULL_TESTS is set", LOREGARDEN_FULL_TESTS="1")
    (entry,) = push_run_log._entries(repo / ".git" / push_run_log.LOG)
    assert entry["requested"] is True


def test_a_landing_is_not_recorded_as_a_push(repo: Path):
    result = _finish(repo, 10, LOREGARDEN_TESTS_BASE="origin/main")
    assert result.stdout == ""
    assert not (repo / ".git" / push_run_log.LOG).exists()


def test_a_run_keeps_its_test_count_and_its_slowest_files_largest_first(tmp_path: Path):
    durations = tmp_path / "file-durations.json"
    files = {f"tests/test_{n}.py": float(n) for n in range(push_run_log.FILE_SECONDS_KEPT + 5)}
    files["tests/test_quick.py"] = push_run_log.FILE_SECONDS_FLOOR / 2
    durations.write_text(json.dumps({"files": files, "running": {}}), encoding="utf-8")
    count = tmp_path / "test-count.json"
    count.write_text(json.dumps({"count": 812}), encoding="utf-8")

    found = push_run_log.measured(durations, count)

    assert found["tests"] == 812
    kept = found["file_seconds"]
    assert len(kept) == push_run_log.FILE_SECONDS_KEPT
    assert kept[0] == ["tests/test_104.py", 104.0]
    assert [seconds for _, seconds in kept] == sorted((s for _, s in kept), reverse=True)
    assert all(seconds >= push_run_log.FILE_SECONDS_FLOOR for _, seconds in kept)


def test_a_run_pytest_never_reached_records_no_measurements(tmp_path: Path):
    assert push_run_log.measured(tmp_path / "absent.json", None) == {}


def test_an_unreadable_durations_file_is_said_and_the_run_still_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    durations = tmp_path / "file-durations.json"
    durations.write_text("{not json", encoding="utf-8")
    assert push_run_log.measured(durations, None) == {}
    assert "could not read the per-file durations" in capsys.readouterr().err


def test_push_run_finish_hands_pytests_measurements_to_the_log(repo: Path, tmp_path: Path):
    durations = tmp_path / "file-durations.json"
    durations.write_text(json.dumps({"files": {"tests/test_a.py": 3.0}}), encoding="utf-8")
    count = tmp_path / "test-count.json"
    count.write_text(json.dumps({"count": 7}), encoding="utf-8")
    _finish(
        repo,
        5,
        LOREGARDEN_FILE_DURATIONS_FILE=str(durations),
        LOREGARDEN_TEST_COUNT_FILE=str(count),
    )
    (entry,) = push_run_log._entries(repo / ".git" / push_run_log.LOG)
    assert entry["tests"] == 7
    assert entry["file_seconds"] == [["tests/test_a.py", 3.0]]
