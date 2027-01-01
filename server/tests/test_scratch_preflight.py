"""A short scratch volume is refused with exit 69 before capacity or a tree cut.

Pre-push `server-tests` and `client-tests` take their capacity lease after
`push-prerequisites.sh`. Land-verify cuts `throwaway_tree` before `_holding`
and runs `npm --prefix client test -- --ci` with no scratch check. The
operator-facing refusal is the verbatim D5 paragraph.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from loregarden.models.domain import GateOutcome
from loregarden.services import land_verification
from loregarden.services.gates.gate_runner import GATE_EX_UNAVAILABLE
from loregarden.services.land_verification import land_verifier
from sqlmodel import Session
from tests.land_receipt_helpers import PASSING_SUITE, build
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.scratch_d5 import assert_d5, d5_paragraph, rounded_mib, watch_free_mib

SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
LEFTHOOK = OWN_CHECKOUT_ROOT / "lefthook.yml"
COPY_SCRIPTS = (
    "push-prerequisites.sh",
    "hook-noninteractive.sh",
    "native-git.sh",
    "test-prerequisites.sh",
    "push-base.sh",
    "ensure-node.sh",
    "server_python.sh",
    "scratch_space.py",
    "scratch_reaper.py",
    "pytest-temp-reap.sh",
    "reap-pytest-temps.sh",
    "select_pytest_targets.py",
)


def _plant_hook_tree(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "hook-root"
    scripts = root / ".lefthook" / "scripts"
    scripts.mkdir(parents=True)
    for name in COPY_SCRIPTS:
        source = SCRIPTS / name
        if source.is_file():
            shutil.copy2(source, scripts / name)
    (root / "server").symlink_to(OWN_CHECKOUT_ROOT / "server")
    jest = root / "client" / "node_modules" / ".bin" / "jest"
    jest.parent.mkdir(parents=True)
    jest.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    jest.chmod(jest.stat().st_mode | stat.S_IEXEC)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return root, scratch


def _record_need(root: Path, volume: Path, nbytes: int) -> None:
    done = subprocess.run(
        [
            sys.executable,
            str(root / ".lefthook" / "scripts" / "scratch_space.py"),
            "record",
            "--repo",
            str(root),
            "--volume",
            str(volume),
            "--bytes",
            str(nbytes),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
    )
    assert done.returncode == 0, done.stderr


def _run_prereq(root: Path, job: str, scratch: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["TMPDIR"] = str(scratch)
    env.pop("GIT_DIR", None)
    env.pop("GIT_WORK_TREE", None)
    return subprocess.run(
        ["bash", str(root / ".lefthook" / "scripts" / "push-prerequisites.sh"), job],
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
        env=env,
    )


@pytest.mark.parametrize("job", ["server-tests", "client-tests"])
def test_pre_push_prerequisites_refuse_a_short_volume_with_d5(tmp_path: Path, job: str) -> None:
    """AC3/AC4. Jest is planted so today's server-tests early-exit cannot hide the miss."""
    root, scratch = _plant_hook_tree(tmp_path)
    free = shutil.disk_usage(scratch).free
    need = free * 2
    _record_need(root, scratch, need)
    aged = scratch / "loregarden-land-verify-oldhook"
    aged.mkdir()
    os.utime(aged, (0, 0))

    with watch_free_mib(scratch) as observed:
        done = _run_prereq(root, job, scratch)

    assert done.returncode == GATE_EX_UNAVAILABLE, (done.returncode, done.stdout, done.stderr)
    assert_d5(done.stderr, scratch, need, 1, observed)
    assert not aged.exists(), "preflight reaps this repository's abandoned temps first"


def test_lefthook_runs_prerequisites_before_the_capacity_lease() -> None:
    body = LEFTHOOK.read_text(encoding="utf-8")
    server_prereq = body.index("name: server-prerequisites")
    server_tests = body.index("name: server-tests")
    client_prereq = body.index("name: client-prerequisites")
    client_tests = body.index("name: client-tests")
    assert server_prereq < server_tests < client_prereq < client_tests
    server_block = body[server_tests:client_prereq]
    client_block = body[client_tests:]
    assert "capacity-run.sh" in server_block
    assert "capacity-run.sh" in client_block
    assert "capacity-run.sh" not in body[server_prereq:server_tests]
    assert "capacity-run.sh" not in body[client_prereq:client_tests]


def test_server_tests_backstop_still_exits_69_with_d5() -> None:
    body = (SCRIPTS / "server-tests.sh").read_text(encoding="utf-8")
    preflight = body.split("scratch_space.py")[1].split("fi")[0]
    assert "exit 69" in preflight
    check = (SCRIPTS / "scratch_space.py").read_text(encoding="utf-8")
    assert "Abandoned temps this repository owns were already reaped." in check
    assert "Free space on" in check
    assert "Hand reaper: .lefthook/scripts/reap-pytest-temps.sh" in check


def test_client_tests_script_refuses_a_short_volume() -> None:
    """Land-verify does not run this script; pre-push client-tests still must refuse."""
    body = (SCRIPTS / "client-tests.sh").read_text(encoding="utf-8")
    assert "scratch_space.py" in body
    assert "exit 69" in body


def test_landing_panel_keeps_unavailable_exit_69_copy() -> None:
    text = (OWN_CHECKOUT_ROOT / "client" / "src" / "lib" / "landingStatus.ts").read_text(
        encoding="utf-8"
    )
    assert "the tests reported they could not run" in text


def test_land_verify_refuses_before_throwaway_tree_or_capacity(
    isolated_db, tmp_path: Path, monkeypatch
) -> None:
    """AC3. Commands are the ones loregarden.yaml names; jest never hits client-tests.sh."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    with Session(isolated_db) as session:
        landing = build(
            session,
            tmp_path,
            "scratch-preflight",
            commands=["npm --prefix client test -- --ci", PASSING_SUITE],
        )
        need = shutil.disk_usage(scratch).free * 2
        _record_need_on_repo(landing.repo, scratch, need)
        cut: list[str] = []
        held: list[str] = []

        def no_tree(*_a, **_k):
            cut.append("tree")
            raise AssertionError("throwaway_tree ran before the scratch preflight")

        def no_lease(*_a, **_k):
            held.append("lease")
            raise AssertionError("_holding ran before the scratch preflight")

        monkeypatch.setattr(land_verification, "throwaway_tree", no_tree)
        monkeypatch.setattr(land_verification, "_holding", no_lease)
        with watch_free_mib(scratch) as observed:
            outcome = land_verifier(session, landing.ticket, landing.workspace)(landing.tip)

    assert cut == []
    assert held == []
    assert outcome.outcome is GateOutcome.UNAVAILABLE
    assert outcome.exit_code == GATE_EX_UNAVAILABLE
    text = (outcome.output or outcome.detail or "").strip()
    assert_d5(text, scratch, need, 1, observed)


def test_d5_assert_rejects_a_free_mib_outside_the_watched_window(tmp_path: Path) -> None:
    """A later disk_usage may drift; a free-MiB the volume never showed still fails."""
    path = tmp_path / "scratch"
    path.mkdir()
    live = shutil.disk_usage(path).free
    fake_free = live + 50 * 1024 * 1024
    text = d5_paragraph(path, fake_free, live * 2, 1)
    with pytest.raises(AssertionError):
        assert_d5(text, path, live * 2, 1, [rounded_mib(live)])


def _record_need_on_repo(repo: Path, volume: Path, nbytes: int) -> None:
    script = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "scratch_space.py"
    done = subprocess.run(
        [
            sys.executable,
            str(script),
            "record",
            "--repo",
            str(repo),
            "--volume",
            str(volume),
            "--bytes",
            str(nbytes),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo,
    )
    assert done.returncode == 0, done.stderr
    ledger = Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    assert (ledger / "loregarden-scratch-runs.jsonl").is_file()
    payload = json.loads((ledger / "loregarden-scratch-runs.jsonl").read_text().splitlines()[-1])
    assert payload["bytes"] == nbytes
