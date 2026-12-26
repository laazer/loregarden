"""CI records each run's profiles and fails a pull request whose suite grew >20% over main.

The arithmetic (per-file seconds, the median, the threshold) is lore-eden's
`profile_delta`, tested there; these tests cover what CI decides: which runs form
main's baseline, what a reused main run records, and that the check reads it.
"""

from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path
from unittest import mock

import pytest
import yaml
from lore_eden.testing import profile_delta
from tests import slow_test_ceiling
from tests.repo_paths import OWN_CHECKOUT_ROOT

SCRIPTS = OWN_CHECKOUT_ROOT / ".github" / "scripts"
CI = OWN_CHECKOUT_ROOT / ".github" / "workflows" / "ci.yml"
REPO = "o/r"
REPO_ID = 7


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


timing = _load("suite_timing")


def _files(scale: float = 1.0) -> dict[str, float]:
    return {f"tests/test_{n}.py": 10.0 * (n + 1) * scale for n in range(12)}


def _profile(files: dict[str, float], suite: str = "server", outcome: str = "passed") -> dict:
    return {
        "schema_version": 1,
        "suite": suite,
        "scope": {"kind": "full", "requested": [], "collected": len(files), "measured": len(files)},
        "tests": [
            {
                "nodeid": f"{path}::test_it",
                "outcome": outcome,
                "metrics": {"total_seconds": s, "setup_seconds": 0.0, "call_seconds": s},
            }
            for path, s in files.items()
        ],
    }


def _run(scale: float = 1.0, outcome: str = "passed", slow: float = 0.0) -> dict[str, dict]:
    """One run's `suite-profiles` artifact: two server shards and the client."""
    files = _files(scale)
    files["tests/test_0.py"] += sum(files.values()) * slow
    shard_1 = {k: v for n, (k, v) in enumerate(files.items()) if n % 2 == 0}
    shard_2 = {k: v for n, (k, v) in enumerate(files.items()) if n % 2 == 1}
    return {
        "server-1.json": _profile(shard_1, outcome=outcome),
        "server-2.json": _profile(shard_2, outcome=outcome),
        "client.json": _profile(
            {f"src/{n}.test.ts": 5.0 * (n + 1) * scale for n in range(12)}, suite="client"
        ),
    }


def _write(directory: Path, run: dict[str, dict]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, doc in run.items():
        (directory / name).write_text(json.dumps(doc))
    return directory


# -- AC2 + AC3 + AC4: main's baseline, and the check that reads it ------------------


@pytest.mark.parametrize(("slow", "exit_code"), [(0.25, 1), (0.10, 0)])
def test_a_pull_request_25_percent_slower_than_main_fails_and_10_percent_passes(
    tmp_path, capsys, slow, exit_code
):
    github = FakeGitHub()
    for n in range(12):
        github.add(timing.PROFILES_ARTIFACT, "main", _run(), run_id=100 + n)
    main_now = _write(tmp_path / "run", _run())
    baseline = tmp_path / "baseline" / timing.BASELINE_FILE
    argv = ["baseline", "--repo", REPO, "--run-id", "1", "--current", str(main_now)]
    with github.patched():
        assert timing.main([*argv, "--work", str(tmp_path / "w1"), "--out", str(baseline)]) == 0
    stored = json.loads(baseline.read_text())
    assert len(stored["suites"]["server"]["runs"]) == profile_delta.DEFAULT_RUNS
    assert stored["suites"]["server"]["runs"][0] == "run"

    github.add(timing.BASELINE_ARTIFACT, "main", {timing.BASELINE_FILE: stored})
    pull = _write(tmp_path / "pull", _run(slow=slow))
    summary = tmp_path / "summary.md"
    argv = ["check", "--repo", REPO, "--current", str(pull), "--work", str(tmp_path / "w2")]
    with github.patched():
        assert timing.main([*argv, "--summary", str(summary)]) == exit_code
    text = summary.read_text()
    assert ("❌ server:" in text) is (exit_code == 1)
    assert "| `tests/test_0.py` |" in text
    assert ("::error title=Suite time::" in capsys.readouterr().out) is (exit_code == 1)


def _check_against_main(tmp_path: Path, pull: dict[str, dict]) -> tuple[int, str]:
    """Store main's baseline from twelve identical runs, then check `pull` against it."""
    github = FakeGitHub()
    for n in range(12):
        github.add(timing.PROFILES_ARTIFACT, "main", _run(), run_id=100 + n)
    baseline = tmp_path / "baseline" / timing.BASELINE_FILE
    argv = [
        "baseline",
        "--repo",
        REPO,
        "--run-id",
        "1",
        "--current",
        str(_write(tmp_path / "m", _run())),
    ]
    with github.patched():
        assert timing.main([*argv, "--work", str(tmp_path / "w1"), "--out", str(baseline)]) == 0
    github.add(
        timing.BASELINE_ARTIFACT, "main", {timing.BASELINE_FILE: json.loads(baseline.read_text())}
    )
    summary = tmp_path / "summary.md"
    argv = ["check", "--repo", REPO, "--current", str(_write(tmp_path / "pull", pull))]
    with github.patched():
        code = timing.main([*argv, "--work", str(tmp_path / "w2"), "--summary", str(summary)])
    return code, summary.read_text()


def test_a_slower_runner_alone_does_not_fail_the_check(tmp_path):
    """Main's own unchanged client runs took 329-560s; a 1.35x runner is not growth."""
    code, text = _check_against_main(tmp_path, _run(scale=1.35))
    assert code == 0, text
    assert "✅ server:" in text
    assert (
        "server: this runner took 1.35x main's median time per file (median over 12 files)" in text
    )


def test_one_file_growing_still_fails_on_a_slower_runner(tmp_path):
    """The runner's speed is a median over files, so one file's growth cannot hide in it."""
    code, text = _check_against_main(tmp_path, _run(scale=1.3, slow=0.25))
    assert code == 1, text
    assert "❌ server:" in text
    assert "server: this runner took 1.30x" in text


def test_a_slowdown_no_runner_explains_still_fails(tmp_path):
    """Every file twice as slow is past the runner speeds main has shown: clamped, and growth."""
    code, text = _check_against_main(tmp_path, _run(scale=2.0))
    assert code == 1, text
    assert "1.50x main's median time per file (median over 12 files) (clamped" in text


def test_a_suite_with_too_few_files_to_read_a_speed_from_is_compared_unscaled(tmp_path):
    """Twelve files where thirteen are needed: no median to trust, so the raw total is compared."""
    with mock.patch.object(timing.calibration, "SPEED_MIN_FILES", 13):
        code, text = _check_against_main(tmp_path, _run(scale=1.35))
    assert code == 1, text
    assert "❌ server:" in text
    assert "server: compared unscaled; fewer than 13 files" in text


# -- the client's runner benchmark --------------------------------------------------


def _benched(scale: float = 1.0, bench_ms: float = 1000.0, version: int = 1) -> dict[str, dict]:
    """A run whose client job also timed the runner benchmark."""
    run = _run(scale)
    run["client.json"]["runner"] = {"version": version, "ms": bench_ms}
    return run


def _check_benched(
    tmp_path: Path, mains: list[dict[str, dict]], pull: dict[str, dict]
) -> tuple[int, str, dict]:
    """Store main's baseline from `mains` (oldest first, the last one this push's), check `pull`."""
    github = FakeGitHub()
    for n, run in enumerate(mains[:-1]):
        github.add(timing.PROFILES_ARTIFACT, "main", run, run_id=100 + n)
    baseline = tmp_path / "baseline" / timing.BASELINE_FILE
    current = str(_write(tmp_path / "m", mains[-1]))
    argv = ["baseline", "--repo", REPO, "--run-id", "1", "--current", current]
    with github.patched():
        assert timing.main([*argv, "--work", str(tmp_path / "w1"), "--out", str(baseline)]) == 0
    stored = json.loads(baseline.read_text())
    github.add(timing.BASELINE_ARTIFACT, "main", {timing.BASELINE_FILE: stored})
    summary = tmp_path / "summary.md"
    argv = ["check", "--repo", REPO, "--current", str(_write(tmp_path / "pull", pull))]
    with github.patched():
        code = timing.main([*argv, "--work", str(tmp_path / "w2"), "--summary", str(summary)])
    return code, summary.read_text(), stored


# Main's runners vary 0.8-1.3x, and its benchmark varied with them.
NOISY_MAIN = [_benched(s, 1000 * s) for s in (0.8, 1.3, 1.0, 1.1, 0.9, 1.2, 1.0, 0.85, 1.25, 1.0)]


def test_a_client_wide_slowdown_the_benchmark_does_not_explain_fails(tmp_path):
    """Every client file 1.4x slower on a normal runner: under the clamp, so only this catches it.

    The cap allows main's largest ratio plus `MARGIN` (1.10x here), and the check
    then allows 20% over that, so a uniform slowdown shows from about 1.32x.
    """
    code, text, stored = _check_benched(tmp_path, NOISY_MAIN, _benched(1.4, 1000))
    assert code == 1, text
    assert "❌ client:" in text
    assert "allows files up to 1.10x, and they took 1.40x" in text
    calibrated = stored["suites"]["client"]["runner"]
    assert calibrated["version"] == 1
    assert len(calibrated["ratios"]) == profile_delta.DEFAULT_RUNS
    assert "runner" not in stored["suites"]["server"]


def test_a_slower_runner_the_benchmark_confirms_passes(tmp_path):
    code, text, _stored = _check_benched(tmp_path, NOISY_MAIN, _benched(1.3, 1300))
    assert code == 0, text
    assert "runner benchmark 1.30x main's agrees" in text


def test_a_slightly_noisy_benchmark_reading_does_not_fail_a_clean_run(tmp_path):
    """The benchmark read the runner 8% fast; the margin over main's ratios absorbs it."""
    code, text, _stored = _check_benched(tmp_path, NOISY_MAIN, _benched(1.2, 1200 / 1.08))
    assert code == 0, text


def test_the_benchmark_waits_for_enough_main_runs(tmp_path):
    """Seven of main's ten runs predate the benchmark: it is not applied, as before it existed."""
    mains = [_run(1.0)] * 7 + [_benched(1.0, 1000)] * 3
    code, text, _stored = _check_benched(tmp_path, mains, _benched(1.3, 1000))
    assert code == 0, text
    assert "runner benchmark not applied: 3 of the 8 main runs it needs" in text


def test_a_benchmark_that_does_not_track_main_s_runners_is_not_applied(tmp_path):
    """On main the benchmark moved apart from the files: it cannot be trusted to fail anyone."""
    mains = [_benched(s, 1000) for s in (0.8, 1.3, 1.0, 1.1, 0.9, 1.2, 1.0, 0.85, 1.25, 1.0)]
    code, text, _stored = _check_benched(tmp_path, mains, _benched(1.3, 1000))
    assert code == 0, text
    assert "runner benchmark not applied: on main's runs it tracks the runner only within" in text


def test_a_changed_benchmark_waits_for_main_runs_of_its_own_version(tmp_path):
    code, text, _stored = _check_benched(tmp_path, NOISY_MAIN, _benched(1.3, 1000, version=2))
    assert code == 0, text
    assert "this run's benchmark is version 2, main's baseline holds version 1" in text


def test_a_run_without_its_benchmark_is_compared_as_before(tmp_path):
    code, text, _stored = _check_benched(tmp_path, NOISY_MAIN, _run(1.3))
    assert code == 0, text
    assert "runner benchmark not applied: this run recorded no benchmark" in text


def test_the_baseline_ignores_main_runs_of_an_older_benchmark(tmp_path):
    mains = [_benched(1.0, 5000, version=1)] * 4 + [_benched(1.0, 1000, version=2)] * 6
    _code, _text, stored = _check_benched(tmp_path, mains, _benched(1.0, 1000, version=2))
    calibrated = stored["suites"]["client"]["runner"]
    assert calibrated["version"] == 2
    assert calibrated["bench_ms"] == 1000
    assert len(calibrated["ratios"]) == 6


def test_the_baseline_reads_only_main_runs_of_this_repository(tmp_path):
    """A pull request, or a fork's branch called main, cannot raise the bar."""
    github = FakeGitHub()
    github.add(timing.PROFILES_ARTIFACT, "main", _run(), run_id=1)
    github.add(timing.PROFILES_ARTIFACT, "feature", _run(9), run_id=2)
    github.add(timing.PROFILES_ARTIFACT, "main", _run(9), run_id=3, fork=True)
    github.add(timing.PROFILES_ARTIFACT, "main", _run(9), run_id=4, expired=True)
    github.add(timing.PROFILES_ARTIFACT, "main", _run(9), run_id=42)
    runs = timing.main_runs(REPO, github.read, github.fetch, tmp_path, skip_run=42, want=10)
    assert [run.name for run in runs] == ["main-1"]


def test_main_is_read_newest_first_until_every_suite_has_its_runs(tmp_path):
    github = FakeGitHub()
    for n in range(5):
        github.add(timing.PROFILES_ARTIFACT, "main", _run(), run_id=10 + n)
    runs = timing.main_runs(REPO, github.read, github.fetch, tmp_path, skip_run=0, want=2)
    assert [run.name for run in runs] == ["main-14", "main-13"]


def test_a_failed_main_run_is_read_but_not_counted(tmp_path):
    github = FakeGitHub()
    github.add(timing.PROFILES_ARTIFACT, "main", _run(), run_id=10)
    github.add(timing.PROFILES_ARTIFACT, "main", _run(outcome="failed"), run_id=11)
    runs = timing.main_runs(REPO, github.read, github.fetch, tmp_path, skip_run=0, want=1)
    assert [run.name for run in runs] == ["main-11", "main-10"]


def test_main_with_no_baseline_yet_warns_and_passes(tmp_path, capsys):
    pull = _write(tmp_path / "pull", _run(slow=0.5))
    argv = ["check", "--repo", REPO, "--current", str(pull), "--work", str(tmp_path / "w")]
    with FakeGitHub().patched():
        assert timing.main(argv) == 0
    assert "::warning title=Suite time::main has stored no baseline yet" in capsys.readouterr().out


def test_github_not_answering_fails_the_check_and_says_why(tmp_path, capsys):
    pull = _write(tmp_path / "pull", _run())

    def refuse(path: str):
        raise timing.CannotTell(f"gh api {path}: HTTP 502")

    argv = ["check", "--repo", REPO, "--current", str(pull), "--work", str(tmp_path / "w")]
    with mock.patch.object(timing, "read_api", refuse):
        assert timing.main(argv) == 1
    assert "could not read main's baseline: gh api" in capsys.readouterr().out


# -- AC1: what a run records --------------------------------------------------------


def _downloaded(root: Path, shards: int = 2) -> Path:
    """The layout download-artifact gives `pattern: profile-*`."""
    for n in range(1, shards + 1):
        shard = root / f"profile-server-{n}"
        shard.mkdir(parents=True)
        (shard / "server.json").write_text(json.dumps(_profile({f"tests/test_{n}.py": 2.0})))
    (root / "profile-client").mkdir(parents=True)
    jest = {
        "numTotalTestSuites": 1,
        "testResults": [
            {"name": "/w/client/src/a.test.ts", "status": "passed", "startTime": 0, "endTime": 3000}
        ],
    }
    (root / "profile-client" / "client-jest.json").write_text(json.dumps(jest))
    return root


def test_a_run_records_every_server_shard_and_the_client_in_one_schema(tmp_path):
    out = tmp_path / "run"
    argv = ["collect", "--profiles", str(_downloaded(tmp_path / "dl"))]
    assert timing.main([*argv, "--client-root", "/w/client", "--out", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == [
        "client.json",
        "server-1.json",
        "server-2.json",
    ]
    measured = profile_delta.measure(profile_delta.load_run(out))
    assert measured["server"].files == {"tests/test_1.py": 2.0, "tests/test_2.py": 2.0}
    assert measured["client"].files == {"src/a.test.ts": 3.0}


def test_a_run_records_the_client_runner_benchmark_beside_its_files(tmp_path):
    root = _downloaded(tmp_path / "dl")
    bench = {"version": 1, "ms": 512, "rounds": [530, 512], "workers": 3}
    (root / "profile-client" / "client-runner.json").write_text(json.dumps(bench))
    out = tmp_path / "run"
    assert (
        timing.main(
            ["collect", "--profiles", str(root), "--client-root", "/w/client", "--out", str(out)]
        )
        == 0
    )
    client = json.loads((out / "client.json").read_text())
    assert client["runner"] == {"version": 1, "ms": 512}
    assert profile_delta.measure(profile_delta.load_run(out))["client"].files == {
        "src/a.test.ts": 3.0
    }


@pytest.mark.parametrize("written", [None, "not json", '{"version": 1}', '{"version": 1, "ms": 0}'])
def test_a_missing_or_malformed_benchmark_is_left_out_and_said(tmp_path, capsys, written):
    root = _downloaded(tmp_path / "dl")
    if written is not None:
        (root / "profile-client" / "client-runner.json").write_text(written)
    out = tmp_path / "run"
    assert (
        timing.main(
            ["collect", "--profiles", str(root), "--client-root", "/w/client", "--out", str(out)]
        )
        == 0
    )
    assert "runner" not in json.loads((out / "client.json").read_text())
    assert "::warning title=Client timing::" in capsys.readouterr().out


def test_a_run_with_no_profiles_at_all_is_an_error(tmp_path, capsys):
    (tmp_path / "dl").mkdir()
    argv = ["collect", "--profiles", str(tmp_path / "dl"), "--client-root", "/w/client"]
    assert timing.main([*argv, "--out", str(tmp_path / "run")]) == 1
    assert "recorded no profiles at all" in capsys.readouterr().out


def _landed(github: FakeGitHub) -> None:
    github.pulls = [
        {"number": 5, "head": {"sha": "head5"}, "merged_at": "x", "merge_commit_sha": "landed"}
    ]


def test_a_reused_main_run_carries_the_server_profiles_of_the_run_that_tested_its_tree(
    tmp_path, capsys
):
    github = FakeGitHub()
    _landed(github)
    github.add(timing.PROFILES_ARTIFACT, "feature", _run(2), run_id=77, head_sha="head5")
    dl = tmp_path / "dl"
    _downloaded(dl, shards=0)
    out = tmp_path / "timing" / "run"
    argv = ["collect", "--profiles", str(dl), "--client-root", "/w/client", "--out", str(out)]
    argv += ["--repo", REPO, "--sha", "landed", "--event", "push", "--ref", timing.MAIN_REF]
    with github.patched(), mock.patch.object(timing.time, "sleep"):
        assert timing.main(argv) == 0
    assert sorted(p.name for p in out.iterdir()) == [
        "client.json",
        "server-1.json",
        "server-2.json",
    ]
    measured = profile_delta.measure(profile_delta.load_run(out))["server"]
    assert measured.total_seconds == pytest.approx(sum(_files(2).values()))
    assert "carried from run 77 on #5" in capsys.readouterr().out


def test_a_reused_main_run_never_carries_a_failed_run(tmp_path):
    github = FakeGitHub()
    _landed(github)
    github.add(timing.PROFILES_ARTIFACT, "feature", _run(outcome="failed"), head_sha="head5")
    shards, why = timing.tested_server(
        REPO, "landed", github.read, github.fetch, tmp_path, sleep=lambda _s: None
    )
    assert shards == []
    assert "no complete server profiles recorded for #5" in why


# -- the 30-minute wall-time ceiling ------------------------------------------------


def _walls(root: Path, *minutes: float) -> Path:
    for n, m in enumerate(minutes, start=1):
        shard = root / f"profile-server-{n}"
        shard.mkdir(parents=True)
        (shard / timing.SERVER_WALL).write_text(json.dumps({"wall_seconds": m * 60}))
    return root


def test_shards_within_30_minutes_in_all_pass(tmp_path):
    assert timing.main(["ceiling", "--profiles", str(_walls(tmp_path, 7, 7, 7, 8.5))]) == 0


def test_one_shard_over_30_minutes_fails(tmp_path, capsys):
    assert timing.main(["ceiling", "--profiles", str(_walls(tmp_path, 31))]) == 1
    assert "profile-server-1 took 31.0 min" in capsys.readouterr().out


def test_shards_each_under_but_summed_over_30_minutes_fail(tmp_path, capsys):
    assert timing.main(["ceiling", "--profiles", str(_walls(tmp_path, 8, 8, 8, 8))]) == 1
    out = capsys.readouterr().out
    assert "the whole suite took 32.0 min over 4 shards" in out
    assert "profile-server-1 took" not in out


def test_a_shard_that_wrote_no_wall_time_fails_rather_than_passing(tmp_path, capsys):
    _walls(tmp_path, 5)
    (tmp_path / "profile-server-2").mkdir()
    assert timing.main(["ceiling", "--profiles", str(tmp_path)]) == 1
    assert f"profile-server-2 has no readable {timing.SERVER_WALL}" in capsys.readouterr().out


def test_a_run_with_no_server_shards_has_nothing_to_hold(tmp_path):
    (tmp_path / "profile-client").mkdir()
    assert timing.main(["ceiling", "--profiles", str(tmp_path)]) == 0


# -- the ceiling at a fast runner's speed -------------------------------------------

SHARDS = 4


def _shard_files(shard: int, scale: float) -> dict[str, float]:
    return {f"tests/test_s{shard}_{n}.py": 10.0 * (n + 1) * scale for n in range(12)}


def _main_run(scale: float = 1.0, bench_ms: float | None = None) -> dict[str, dict]:
    """A run of four server shards, every file `scale` times its fast-runner time."""
    run = {}
    for shard in range(1, SHARDS + 1):
        profile = _profile(_shard_files(shard, scale))
        if bench_ms is not None:
            profile[timing.server_ceiling.SHARD_RUNNER] = {"version": 1, "ms": bench_ms}
        run[f"server-{shard}.json"] = profile
    run["client.json"] = _profile({f"src/{n}.test.ts": 5.0 * (n + 1) for n in range(12)}, "client")
    return run


def _store_main(github: FakeGitHub, tmp_path: Path, mains: list[dict[str, dict]]) -> dict:
    """Store main's baseline from `mains`, oldest first, the last one this push's."""
    for n, run in enumerate(mains[:-1]):
        github.add(timing.PROFILES_ARTIFACT, "main", run, run_id=100 + n)
    baseline = tmp_path / "baseline" / timing.BASELINE_FILE
    current = str(_write(tmp_path / "m", mains[-1]))
    argv = ["baseline", "--repo", REPO, "--run-id", "1", "--current", current]
    with github.patched():
        assert timing.main([*argv, "--work", str(tmp_path / "w1"), "--out", str(baseline)]) == 0
    stored = json.loads(baseline.read_text())
    github.add(timing.BASELINE_ARTIFACT, "main", {timing.BASELINE_FILE: stored})
    return stored


def _downloaded_shards(
    root: Path, minutes: float, scale: float, bench_ms: float | None = None
) -> Path:
    """What the ceiling step downloads: each shard's profile, wall time and benchmark."""
    for shard in range(1, SHARDS + 1):
        directory = root / f"profile-server-{shard}"
        directory.mkdir(parents=True)
        profile = _profile(_shard_files(shard, scale))
        (directory / timing.SERVER_PROFILE).write_text(json.dumps(profile))
        (directory / timing.SERVER_WALL).write_text(json.dumps({"wall_seconds": minutes * 60}))
        if bench_ms is not None:
            bench = {"version": 1, "ms": bench_ms}
            (directory / timing.server_ceiling.SHARD_BENCH_FILE).write_text(json.dumps(bench))
    return root


def _ceiling_at_fast_runner(github: FakeGitHub, tmp_path: Path, shards: Path) -> int:
    argv = ["ceiling", "--profiles", str(shards), "--repo", REPO, "--work", str(tmp_path / "c")]
    with github.patched():
        return timing.main(argv)


# Main's shards drew fast runners and slow ones (1.45x), six slow runs in ten.
MIXED_MAIN = [_main_run(s) for s in (1.45, 1.0, 1.45, 1.45, 1.0, 1.45, 1.0, 1.45, 1.0, 1.45)]


def test_the_baseline_keeps_each_file_s_time_on_a_fast_runner(tmp_path):
    """Slow runners were most of main's draws; the median is theirs, the stored time is not."""
    stored = _store_main(FakeGitHub(), tmp_path, MIXED_MAIN)
    server = stored["suites"]["server"]
    assert server["fast_files"] == {
        path: seconds
        for shard in range(1, SHARDS + 1)
        for path, seconds in _shard_files(shard, 1.0).items()
    }
    assert server["files"]["tests/test_s1_0.py"] == pytest.approx(14.5)


def test_a_suite_on_slow_runners_is_held_at_a_fast_runner_s_time(tmp_path, capsys):
    """33 minutes as it ran, on four runners 1.45x slow: 22.8 at a fast runner's speed."""
    github = FakeGitHub()
    _store_main(github, tmp_path, MIXED_MAIN)
    shards = _downloaded_shards(tmp_path / "dl", 8.25, 1.45)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 0
    out = capsys.readouterr().out
    assert "profile-server-1: 8.2 min as it ran, 5.7 at a fast runner (files took 1.45x" in out
    assert "all 4 shards: 22.8 min at a fast runner (ceiling 30" in out


def test_a_suite_that_grew_fails_the_ceiling_on_fast_runners(tmp_path, capsys):
    github = FakeGitHub()
    _store_main(github, tmp_path, MIXED_MAIN)
    shards = _downloaded_shards(tmp_path / "dl", 8.0, 1.0)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 1
    assert "the whole suite took 32.0 min over 4 shards at a fast runner" in capsys.readouterr().out


def test_a_slowdown_past_every_runner_counts_as_growth(tmp_path, capsys):
    """Every file 2x: past the slowest runner measured, so only 1.6x of it is the runner."""
    github = FakeGitHub()
    _store_main(github, tmp_path, MIXED_MAIN)
    shards = _downloaded_shards(tmp_path / "dl", 13.0, 2.0)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 1
    out = capsys.readouterr().out
    assert "files took 2.00x a fast runner's time over 12 files (clamped" in out
    assert "the whole suite took 32.5 min" in out


def test_a_shard_is_never_read_as_faster_than_a_fast_runner(tmp_path, capsys):
    github = FakeGitHub()
    _store_main(github, tmp_path, MIXED_MAIN)
    shards = _downloaded_shards(tmp_path / "dl", 7.0, 0.9)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 0
    assert "7.0 min as it ran, 7.0 at a fast runner" in capsys.readouterr().out


# Main's benchmark tracked its runners: 1000ms on fast ones, 1450ms on slow ones.
BENCHED_MAIN = [_main_run(s, 1000 * s) for s in (1.45, 1.0, 1.45, 1.0, 1.45, 1.0, 1.45, 1.0)]


def test_a_shard_slower_than_its_benchmark_allows_counts_the_rest_as_growth(tmp_path, capsys):
    """Files 1.45x on a runner the benchmark reads as fast: the change, not the runner."""
    github = FakeGitHub()
    stored = _store_main(github, tmp_path, BENCHED_MAIN)
    assert len(stored["suites"]["server"][timing.server_ceiling.SHARD_RUNNER]["ratios"]) == 32
    shards = _downloaded_shards(tmp_path / "dl", 9.0, 1.45, bench_ms=1000)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 1
    out = capsys.readouterr().out
    assert "allows files up to 1.10x, and they took 1.45x, so the difference counts" in out
    assert "the whole suite took 32.7 min over 4 shards at a fast runner" in out


def test_a_slow_runner_its_benchmark_confirms_passes(tmp_path, capsys):
    github = FakeGitHub()
    _store_main(github, tmp_path, BENCHED_MAIN)
    shards = _downloaded_shards(tmp_path / "dl", 8.25, 1.45, bench_ms=1450)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 0
    # Main's benchmark median sits between its fast and slow runners.
    assert "runner benchmark 1.18x main's agrees" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("stored_baseline", "said"),
    [
        (None, "main has stored no baseline yet"),
        ({}, "main's stored baseline predates fast-runner times"),
    ],
)
def test_without_fast_runner_times_the_walls_are_held_as_they_ran(
    tmp_path, capsys, stored_baseline, said
):
    github = FakeGitHub()
    if stored_baseline is not None:
        stale = {"suites": {"server": {"files": {}, "runs": []}}}
        github.add(timing.BASELINE_ARTIFACT, "main", {timing.BASELINE_FILE: stale})
    shards = _downloaded_shards(tmp_path / "dl", 8.25, 1.45)
    assert _ceiling_at_fast_runner(github, tmp_path, shards) == 1
    out = capsys.readouterr().out
    assert f"::warning title=Server wall time::held as they ran: {said}" in out
    assert "the whole suite took 33.0 min over 4 shards as they ran" in out


def test_github_not_answering_holds_the_walls_as_they_ran(tmp_path, capsys):
    def refuse(path: str):
        raise timing.CannotTell(f"gh api {path}: HTTP 502")

    shards = _downloaded_shards(tmp_path / "dl", 8.25, 1.45)
    argv = ["ceiling", "--profiles", str(shards), "--repo", REPO, "--work", str(tmp_path / "c")]
    with mock.patch.object(timing, "read_api", refuse):
        assert timing.main(argv) == 1
    assert "held as they ran: could not read main's baseline: gh api" in capsys.readouterr().out


def test_a_run_records_each_server_shard_s_benchmark_in_its_profile(tmp_path, capsys):
    root = _downloaded(tmp_path / "dl")
    bench = {"version": 1, "ms": 700, "rounds": [700], "workers": 3}
    (root / "profile-server-1" / timing.server_ceiling.SHARD_BENCH_FILE).write_text(
        json.dumps(bench)
    )
    out = tmp_path / "run"
    argv = ["collect", "--profiles", str(root), "--client-root", "/w/client", "--out", str(out)]
    assert timing.main(argv) == 0
    first = json.loads((out / "server-1.json").read_text())
    second = json.loads((out / "server-2.json").read_text())
    assert first[timing.server_ceiling.SHARD_RUNNER] == {"version": 1, "ms": 700}
    assert timing.server_ceiling.SHARD_RUNNER not in second
    assert "::warning title=Server timing::profile-server-2: no runner benchmark" in (
        capsys.readouterr().out
    )
    assert "runner" not in first


# -- the workflow -------------------------------------------------------------------


@pytest.fixture(name="jobs", scope="module")
def jobs_fixture() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _step(job: dict, name: str) -> dict:
    [step] = [step for step in job["steps"] if step.get("name") == name]
    return step


def test_both_suites_upload_their_timings_on_every_run(jobs):
    test = _step(jobs["client"], "Test")["run"]
    assert f"--json --outputFile=../.profile/{timing.JEST_RESULTS}" in test
    # jest writes the file but not its directory; a green suite failed CI without it.
    assert test.splitlines()[0] == "mkdir -p ../.profile"
    upload = _step(jobs["client"], "Upload the client suite's timings")
    assert upload["if"] == "always()"
    assert upload["with"]["name"] == "profile-client"
    assert upload["with"]["path"].split() == [
        f".profile/{timing.JEST_RESULTS}",
        f".profile/{timing.calibration.BENCH_FILE}",
    ]
    names = [step.get("name") for step in jobs["client"]["steps"]]
    assert names.index("Runner benchmark") == names.index("Test") - 1
    bench = _step(jobs["client"], "Runner benchmark")
    assert f"> ../.profile/{timing.calibration.BENCH_FILE}" in bench["run"]
    assert (SCRIPTS / "runner_bench.mjs").is_file()
    server = _step(jobs["server-tests"], "Upload the server suite's profile")
    assert server["if"] == "always()"
    assert server["with"]["path"].split() == [
        f".profile/{timing.SERVER_PROFILE}",
        f".profile/{timing.SERVER_WALL}",
        f".profile/{timing.server_ceiling.SHARD_BENCH_FILE}",
        f".profile/{timing.server_ceiling.SHARD_MACHINE_FILE}",
        # A glob, not the bare name: under xdist each worker writes its own
        # could-not-run sidecar, and `suite_timing.py skips` reads all of them.
        f".profile/{timing.SIDECAR_FILE.replace('.json', '*.json')}",
    ]
    names = [step.get("name") for step in jobs["server-tests"]["steps"]]
    assert names.index("Runner benchmark") < names.index("Pytest")
    shard_bench = _step(jobs["server-tests"], "Runner benchmark")
    assert shard_bench["continue-on-error"] is True
    assert f"> ../.profile/{timing.server_ceiling.SHARD_BENCH_FILE}" in shard_bench["run"]
    assert f"> ../.profile/{timing.server_ceiling.SHARD_MACHINE_FILE}" in shard_bench["run"]
    pytest_step = _step(jobs["server-tests"], "Pytest")["run"]
    assert f"> ../.profile/{timing.SERVER_WALL}" in pytest_step
    assert pytest_step.rstrip().endswith("exit $code")


def test_the_named_check_records_every_run_and_compares_only_pull_requests(jobs):
    job = jobs["suite-timing"]
    assert job["name"] == "Suite time (vs main)"
    assert job["needs"] == ["server-tests", "client"]
    assert job["if"] == "${{ !cancelled() }}"
    assert "if" not in _step(job, "Collect this run's profiles")
    assert _step(job, "Upload this run's profiles")["with"]["name"] == timing.PROFILES_ARTIFACT
    main_push = "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert _step(job, "Store main's baseline")["if"] == main_push
    stored = _step(job, "Upload main's baseline")
    assert stored["if"] == main_push
    assert stored["with"]["name"] == timing.BASELINE_ARTIFACT
    assert stored["with"]["path"].endswith(timing.BASELINE_FILE)
    assert _step(job, "Compare with main's baseline")["if"] == "github.event_name == 'pull_request'"
    assert job["permissions"]["actions"] == "read"
    ceiling = _step(job, "Server wall time (30-minute ceiling)")
    assert ceiling["if"] == "${{ !cancelled() }}"
    assert "suite_timing.py ceiling" in ceiling["run"]
    assert '--repo "$GITHUB_REPOSITORY" --work .timing/ceiling' in ceiling["run"]


# -- tests near the per-test ceiling -------------------------------------------------


def _timed(seconds: dict[str, float]) -> dict[str, dict]:
    """A run whose server shard holds exactly these tests, each with these call seconds."""
    run = _run()
    run["server-1.json"]["tests"] = [
        {
            "nodeid": nodeid,
            "outcome": "passed",
            "metrics": {"total_seconds": s + 0.1, "setup_seconds": 0.1, "call_seconds": s},
        }
        for nodeid, s in seconds.items()
    ]
    run["server-1.json"]["scope"].update(collected=len(seconds), measured=len(seconds))
    del run["server-2.json"]
    return run


@pytest.fixture(name="server_tests")
def _server_tests(tmp_path):
    """A server tests dir whose ceiling is 5s, with one ratchet entry and one marked test."""
    tests = tmp_path / "server" / "tests"
    tests.mkdir(parents=True)
    (tests / "slow_test_ceiling.py").write_text("CEILING_SECONDS = 5.0\n")
    (tests / "slow_test_ratchet.py").write_text(
        'INHERITED = frozenset({"tests/test_old.py::test_listed"})\n'
    )
    (tests / "test_marked.py").write_text(
        "import pytest\n\n\nclass TestIt:\n"
        '    @pytest.mark.slow(reason="it builds a repository")\n'
        "    def test_marked(self, n):\n        pass\n"
    )
    with mock.patch.object(timing, "SERVER_TESTS", tests):
        yield tests


CREEPING = {
    "tests/test_scan.py::test_creeping": 3.6,
    "tests/test_scan.py::test_comfortable": 3.4,
    "tests/test_old.py::test_listed": 4.0,
    "tests/test_marked.py::TestIt::test_marked[1]": 4.0,
}


def test_a_test_whose_median_on_main_nears_the_ceiling_is_named_on_every_pull_request(
    tmp_path, capsys, server_tests
):
    """A 3.6s call is past 70% of 5s and a 3.4s one is not (setup is not read); the
    ratchet's and the marked test cannot fail, so are not named."""
    mains = [_timed(CREEPING) for _ in range(10)]
    code, text, stored = _check_benched(tmp_path, mains, _timed(CREEPING))
    assert code == 0, text
    assert stored["suites"]["server"]["near_ceiling"] == [
        {"nodeid": "tests/test_marked.py::TestIt::test_marked[1]", "seconds": 4.0},
        {"nodeid": "tests/test_old.py::test_listed", "seconds": 4.0},
        {"nodeid": "tests/test_scan.py::test_creeping", "seconds": 3.6},
    ]
    assert "- `tests/test_scan.py::test_creeping`: 3.60s" in text
    named = text.split("### Near the per-test ceiling", 1)[1]
    assert "test_listed" not in named
    assert "test_marked" not in named
    out = capsys.readouterr().out
    assert (
        "::warning title=Near the per-test ceiling::tests/test_scan.py::test_creeping takes "
        "3.60s on main (median), 72% of the 5s ceiling" in out
    )
    assert out.count("::warning title=Near the per-test ceiling::") == 1


def test_one_slow_run_of_a_test_does_not_name_it(tmp_path, capsys, server_tests):
    """First-touch work makes a test 2.6-5.8x slower in a single run; the median ignores it."""
    mains = [_timed({"tests/test_x.py::test_x": 1.0}) for _ in range(10)]
    mains[3] = _timed({"tests/test_x.py::test_x": 5.8})
    mains[7] = _timed({"tests/test_x.py::test_x": 4.4})
    code, text, stored = _check_benched(tmp_path, mains, mains[0])
    assert code == 0, text
    assert stored["suites"]["server"]["near_ceiling"] == []
    assert "Near the per-test ceiling" not in text
    assert "Near the per-test ceiling" not in capsys.readouterr().out


def test_only_the_call_is_read_not_a_shared_fixture_landing_in_setup():
    """On main, a module's scenario put 0.01-11s in whichever test met it first."""
    near_ceiling = timing.near_ceiling
    landed = {"setup_seconds": 11.0, "call_seconds": 0.01}
    errored = {"setup_seconds": 4.0}
    profile = {
        "suite": "server",
        "tests": [
            {"nodeid": "t::first", "outcome": "passed", "metrics": landed},
            {"nodeid": "t::errored", "outcome": "error", "metrics": errored},
        ],
    }
    assert near_ceiling.medians([[profile]]) == {"t::first": 0.01}


def test_a_baseline_from_before_the_list_says_it_was_not_read(tmp_path, server_tests):
    base = {"suites": {"server": {"runs": [], "files": {}, "total_seconds": 0}}}
    annotations, text = timing.near_ceiling_report(base)
    assert annotations == []
    assert "Not read: main's stored baseline predates it." in text


def test_the_ceiling_and_exemptions_are_the_server_suite_s_own():
    near_ceiling = timing.near_ceiling
    ceiling = OWN_CHECKOUT_ROOT / "server" / "tests" / "slow_test_ceiling.py"
    assert timing.SERVER_TESTS == ceiling.parent
    assert near_ceiling.ceiling_seconds(timing.SERVER_TESTS) == slow_test_ceiling.CEILING_SECONDS
    inherited, marked = near_ceiling.exempt(timing.SERVER_TESTS)
    assert len(inherited) > 0
    assert any(name.startswith("tests/test_hive_run_fixtures.py::") for name in marked)


# -- a fake GitHub ------------------------------------------------------------------


def _zipped(members: dict[str, dict]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, doc in members.items():
            archive.writestr(name, json.dumps(doc))
    return buffer.getvalue()


class FakeGitHub:
    def __init__(self) -> None:
        self.listed: dict[str, list[dict]] = {}
        self.blobs: dict[int, bytes] = {}
        self.pulls: list[dict] = []
        self.next_id = 1000

    def add(  # noqa: PLR0913 - one fake artifact's every distinguishing field
        self,
        name: str,
        branch: str,
        members: dict[str, dict],
        run_id: int | None = None,
        head_sha: str = "",
        fork: bool = False,
        expired: bool = False,
    ) -> None:
        """Added oldest first; GitHub lists them back newest first."""
        self.next_id += 1
        self.blobs[self.next_id] = _zipped(members)
        self.listed.setdefault(name, []).append(
            {
                "id": self.next_id,
                "expired": expired,
                "created_at": f"2026-11-01T00:{self.next_id - 1000:02d}:00Z",
                "workflow_run": {
                    "id": run_id or self.next_id,
                    "repository_id": REPO_ID,
                    "head_repository_id": REPO_ID + 1 if fork else REPO_ID,
                    "head_branch": branch,
                    "head_sha": head_sha,
                },
            }
        )

    def read(self, path: str):
        if path.startswith(f"repos/{REPO}/commits/"):
            return self.pulls
        name = path.split("name=", 1)[1].split("&", 1)[0]
        page = int(path.rsplit("page=", 1)[1])
        listed = list(reversed(self.listed.get(name, [])))
        return {"artifacts": listed[(page - 1) * 100 : page * 100]}

    def fetch(self, repo: str, artifact_id: int) -> bytes:
        assert repo == REPO
        return self.blobs[artifact_id]

    def patched(self):
        return mock.patch.multiple(timing, read_api=self.read, fetch_zip=self.fetch)
