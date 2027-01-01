"""The scratch volume: a measured requirement, an ENOSPC that says so, an invariant.

A pre-push suite that fills TMPDIR dies inside whichever test was writing, so
ENOSPC reads as a flaky test and is not one (lg-carry-product-3354). Three
things stop that: the run removes its own basetemp and says when it could not,
the hook refuses a volume with less room than a suite has been *measured* to
need, and an invariant watches the same volume between pushes.

The requirement is never guessed: with nothing measured there is no requirement
and nothing is reported.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from loregarden.services import scratch_space_invariant as inv
from loregarden.services.gates.gate_runner import GATE_EX_UNAVAILABLE
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.scratch_d5 import assert_d5, watch_free_mib

# The scripts under test are this branch's copies: a branch that changes either of
# them is asserting about its own change, and REPO_ROOT follows
# LOREGARDEN_REPO_ROOT to the primary checkout, which would grade main's copy.
SCRATCH = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_space.py"
SERVER_TESTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "server-tests.sh"


def _run(*args: str, repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRATCH), *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo,
    )


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    return repo


def test_nothing_measured_means_no_requirement(tmp_path: Path) -> None:
    """A number nobody measured is not a threshold: check passes and says unmeasured."""
    repo = _repo(tmp_path)
    need = _run("need", "--repo", str(repo), "--json", repo=repo)
    assert json.loads(need.stdout)["bytes"] is None
    done = _run("check", "--repo", str(repo), "--path", str(tmp_path), repo=repo)
    assert done.returncode == 0, done.stderr
    assert "unmeasured" in done.stdout


def test_the_requirement_is_the_largest_run_measured(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for size in (5_000_000, 41_000_000, 12_000_000):
        assert (
            _run(
                "record",
                "--repo",
                str(repo),
                "--volume",
                str(tmp_path),
                "--bytes",
                str(size),
                repo=repo,
            ).returncode
            == 0
        )
    need = json.loads(_run("need", "--repo", str(repo), "--json", repo=repo).stdout)
    assert need["bytes"] == 41_000_000
    assert need["volumes"] == [str(tmp_path)]


def test_a_volume_short_of_the_measured_need_is_reported_as_enospc(tmp_path: Path) -> None:
    """The failure names the volume, its free bytes and the reaper to run."""
    repo = _repo(tmp_path)
    free = shutil.disk_usage(tmp_path).free
    _run(
        "record",
        "--repo",
        str(repo),
        "--volume",
        str(tmp_path),
        "--bytes",
        str(free * 2),
        repo=repo,
    )
    with watch_free_mib(tmp_path) as observed:
        done = _run("check", "--repo", str(repo), "--path", str(tmp_path), repo=repo)
    assert done.returncode == 1
    recorded_need = free * 2
    assert_d5(done.stderr, tmp_path, recorded_need, 1, observed)


def test_the_run_removes_its_own_temp_root_and_says_when_it_could_not() -> None:
    """The trap's release: measure, record, remove — and warn on a tree it cannot remove."""
    body = SERVER_TESTS.read_text(encoding="utf-8")
    assert "release_pytest_temp_root" in body
    assert "could not remove this run's temp root" in body
    # The trap runs it on every exit, pass or fail, after the run is reported.
    trap = next(line for line in body.splitlines() if line.startswith("trap "))
    assert "release_pytest_temp_root" in trap
    assert "report_scratch_space_on_failure" in trap


def test_the_release_warns_on_a_root_it_cannot_remove(tmp_path: Path) -> None:
    """Extracted from the hook so the warning is proved, not just present in the text."""
    root = tmp_path / "loregarden-pytest-stuck"
    root.mkdir()
    (root / "file").write_text("x")
    script = f"""
    RUN_TEMP="{root}"
    if [ -d "$RUN_TEMP" ] && ! rm -rf "$RUN_TEMP" 2>/dev/null; then
      echo "server-tests: WARNING: could not remove this run's temp root $RUN_TEMP" >&2
    fi
    """
    os.chmod(tmp_path, 0o500)
    try:
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    finally:
        os.chmod(tmp_path, 0o700)
    assert "could not remove this run's temp root" in done.stderr


def test_the_invariant_is_silent_until_a_suite_has_been_measured(tmp_path: Path) -> None:
    assert inv.measured_need(tmp_path / "missing.jsonl", time.time())["bytes"] is None
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("")
    assert inv.measured_need(ledger, time.time())["bytes"] is None


def test_the_invariant_drops_measurements_outside_the_window(tmp_path: Path) -> None:
    now = time.time()
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps({"at": now - (inv.KEEP_DAYS + 1) * inv.DAY, "volume": "/v", "bytes": 9})
        + "\n"
        + json.dumps({"at": now, "volume": "/v", "bytes": 4})
        + "\n"
    )
    assert inv.measured_need(ledger, now) == {"bytes": 4, "volumes": ["/v"]}


def test_an_unreadable_line_is_skipped_not_fatal(tmp_path: Path) -> None:
    now = time.time()
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("{not json\n" + json.dumps({"at": now, "volume": "/v", "bytes": 7}) + "\n")
    assert inv.measured_need(ledger, now)["bytes"] == 7


def _abandoned(tmp_path: Path, name: str = "loregarden-pytest-dead") -> Path:
    """A run temp whose stamped owner is gone: what the reaper would remove."""
    root = tmp_path / name
    root.mkdir()
    (root / "owner.pid").write_text("999999999\n", encoding="utf-8")
    return root


def test_the_invariant_reports_a_volume_that_no_longer_holds_a_suite(tmp_path, monkeypatch) -> None:
    ledger = tmp_path / "ledger.jsonl"
    volume = tmp_path / "scratch"
    volume.mkdir()
    _abandoned(volume)
    ledger.write_text(
        json.dumps({"at": time.time(), "volume": str(volume), "bytes": 8 << 30}) + "\n"
    )
    monkeypatch.setattr(inv, "_ledger_path", lambda: ledger)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: 100 << 20)
    violations = inv.scratch_volumes_hold_a_suite(None)
    assert [v.subject_id for v in violations] == [str(volume)]
    assert "100 MiB free" in violations[0].detail
    assert "8192 MiB" in violations[0].detail
    assert "1 abandoned run temp" in violations[0].detail


def test_a_short_volume_with_nothing_abandoned_is_not_reported(tmp_path, monkeypatch) -> None:
    """Nothing the reaper can free is nothing this pass repairs, so it refires forever.

    The run itself is still refused: `server-tests.sh` checks the volume before
    pytest writes a byte.
    """
    volume = tmp_path / "scratch"
    volume.mkdir()
    live = volume / "loregarden-pytest-live"
    live.mkdir()
    (live / "owner.pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps({"at": time.time(), "volume": str(volume), "bytes": 8 << 30}) + "\n"
    )
    monkeypatch.setattr(inv, "_ledger_path", lambda: ledger)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: 100 << 20)
    assert inv.scratch_volumes_hold_a_suite(None) == []


def test_an_unstamped_run_temp_counts_only_once_it_is_stale(tmp_path) -> None:
    volume = tmp_path / "scratch"
    volume.mkdir()
    fresh = volume / "loregarden-pytest-fresh"
    fresh.mkdir()
    now = time.time()
    assert inv.abandoned_roots(str(volume), now) == []
    assert inv.abandoned_roots(str(volume), now + (inv.STALE_MINUTES + 1) * 60) == [fresh]


def test_the_invariant_is_quiet_when_the_volume_still_holds_one(tmp_path, monkeypatch) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps({"at": time.time(), "volume": "/scratch", "bytes": 1 << 20}) + "\n"
    )
    monkeypatch.setattr(inv, "_ledger_path", lambda: ledger)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: 8 << 30)
    assert inv.scratch_volumes_hold_a_suite(None) == []


def test_a_volume_whose_free_space_cannot_be_read_is_not_reported(tmp_path, monkeypatch) -> None:
    """An unreadable volume is logged by _free_bytes, never reported as full."""
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"at": time.time(), "volume": "/gone", "bytes": 1 << 30}) + "\n")
    monkeypatch.setattr(inv, "_ledger_path", lambda: ledger)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: None)
    assert inv.scratch_volumes_hold_a_suite(None) == []


def test_the_repair_runs_the_hooks_own_reaper_on_each_short_volume(monkeypatch) -> None:
    from loregarden.services.invariants import Violation

    calls: list[list[str]] = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "reaped 1 abandoned pytest temp root(s)", "")

    monkeypatch.setattr(inv.subprocess, "run", fake_run)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: 9 << 30)
    violation = Violation(subject_id="/scratch", ticket_id=None, entered_at=None, detail="full")
    assert inv.reap_scratch_volumes(None, [violation]) == 1
    assert calls and calls[0][1] == "/scratch"
    assert calls[0][0].endswith("reap-pytest-temps.sh")


def test_the_repair_does_nothing_without_violations(monkeypatch) -> None:
    def refuse(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("the repair shelled out with nothing to repair")

    monkeypatch.setattr(inv.subprocess, "run", refuse)
    assert inv.reap_scratch_volumes(None, []) == 0


def test_a_finished_default_basetemp_counts_as_reclaimable(tmp_path, monkeypatch) -> None:
    """The mirror must see every root the reaper can free, or it stays silent wrongly.

    pytest's own `pytest-of-*/pytest-N` roots are what filled this machine's
    volume; the run `current` points at is the live one and is not counted.
    """
    volume = tmp_path / "scratch"
    parent = volume / "pytest-of-someone"
    live = parent / "pytest-1059"
    finished = parent / "pytest-1058"
    for root in (live, finished):
        root.mkdir(parents=True)
    (parent / "current").symlink_to(live)
    an_hour_ago = time.time() - 3600
    for root in (live, finished):
        os.utime(root, (an_hour_ago, an_hour_ago))

    assert inv.abandoned_roots(str(volume), time.time()) == [finished]


def test_abandoned_roots_count_haste_map_perf_cache_and_unowned_land_verify(
    tmp_path, monkeypatch
) -> None:
    """AC6: the invariant matcher is the reaper registry, not the old three globs.

    Live land-verify holders stamp OWNER_FILE via make_holder, not owner.pid.
    """
    from loregarden.services.land_verify_checkouts import LAND_VERIFY_HOLDER_PREFIX
    from loregarden.services.temp_holders import make_holder

    volume = tmp_path / "scratch"
    volume.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(volume))
    jest = volume / "jest_dx"
    haste = jest / "haste-map-stale"
    perf = jest / "perf-cache-stale"
    land = volume / "loregarden-land-verify-unowned"
    for path in (haste, perf):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    land.mkdir(parents=True)
    live = make_holder(LAND_VERIFY_HOLDER_PREFIX)
    two_days_ago = time.time() - 2 * 24 * 3600
    for path in (haste, perf, land, live):
        os.utime(path, (two_days_ago, two_days_ago))

    found = set(inv.abandoned_roots(str(volume), time.time()))
    assert haste in found
    assert perf in found
    assert land in found
    assert live not in found, "BREAK: owner.pid-only liveness misses a live land-verify holder"


def test_the_invariant_reports_a_short_volume_holding_an_abandoned_haste_map(
    tmp_path, monkeypatch
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    volume = tmp_path / "scratch"
    jest = volume / "jest_dx"
    jest.mkdir(parents=True)
    haste = jest / "haste-map-abandoned"
    haste.write_bytes(b"x")
    two_days_ago = time.time() - 2 * 24 * 3600
    os.utime(haste, (two_days_ago, two_days_ago))
    ledger.write_text(
        json.dumps({"at": time.time(), "volume": str(volume), "bytes": 8 << 30}) + "\n"
    )
    monkeypatch.setattr(inv, "_ledger_path", lambda: ledger)
    monkeypatch.setattr(inv, "_free_bytes", lambda volume: 100 << 20)
    violations = inv.scratch_volumes_hold_a_suite(None)
    assert [v.subject_id for v in violations] == [str(volume)]
    assert "1 abandoned run temp" in violations[0].detail


def test_a_stale_jest_cache_counts_and_a_fresh_one_does_not(tmp_path) -> None:
    volume = tmp_path / "scratch"
    jest = volume / "jest_dx"
    stale = jest / "jest-transform-cache-aaaa"
    fresh = jest / "jest-transform-cache-bbbb"
    for cache in (stale, fresh):
        cache.mkdir(parents=True)
    two_days_ago = time.time() - 2 * 24 * 3600
    os.utime(stale, (two_days_ago, two_days_ago))

    assert inv.abandoned_roots(str(volume), time.time()) == [stale]


def test_the_hook_reports_a_full_volume_as_could_not_run_not_as_a_red() -> None:
    """Exit 69, because no test ran: a 2 is a verdict on the code, and stands.

    `land_verification.run_verify_command` reads `GATE_EX_UNAVAILABLE` as "the
    command reported that it could not run" and 2 as a red, and
    `landing_refused` stands a FAILED refusal until a tip moves. A full scratch
    volume answering 2 therefore wedged every later landing of
    lg-carry-product-3506 at the same tips: nothing a repair turn could fix,
    and no re-run once the volume was freed.
    """
    body = SERVER_TESTS.read_text(encoding="utf-8")
    preflight = body.split(
        'if ! bash "$LEFTHOOK_SCRIPTS/server_python.sh" "$LEFTHOOK_SCRIPTS/scratch_space.py" check'
    )[1].split("fi")[0]
    assert "exit 69" in preflight
    assert "exit 2" not in preflight
    assert GATE_EX_UNAVAILABLE == 69
