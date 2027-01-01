"""Pre-push and land-verify print PACKAGE-TREE-MOVED from the sidecar, not pytest text.

Copy D6 is artifact bdb0ebe6. The helper is extracted from this branch's
server-tests.sh, the same way test_push_run_log extracts push_run_finish.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

from tests.repo_paths import OWN_CHECKOUT_ROOT

SERVER_TESTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "server-tests.sh"
HOOK_SIDECAR_ENV = "LOREGARDEN_PACKAGE_DRIFT_FILE"
D6_REFUSAL = (
    "This red is the tree moving rather than a code defect. Retry git push on a stable checkout."
)


def _script() -> str:
    return SERVER_TESTS.read_text(encoding="utf-8")


def _helper_body() -> str:
    match = re.search(r"^report_package_tree_drift\(\) \{\n.*?^\}\n", _script(), re.M | re.S)
    assert match, "server-tests.sh defines report_package_tree_drift"
    return match.group(0)


def _report(sidecar: Path | None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if sidecar is None:
        env.pop(HOOK_SIDECAR_ENV, None)
    else:
        env[HOOK_SIDECAR_ENV] = str(sidecar)
    script = _helper_body() + "report_package_tree_drift\n"
    return subprocess.run(
        ["bash", "-euc", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def d6_block(
    *, changed: tuple[str, ...] = (), added: tuple[str, ...] = (), removed: tuple[str, ...] = ()
) -> str:
    paths = (*changed, *added, *removed)
    lines = [
        f"PACKAGE-TREE-MOVED: {len(paths)} server/loregarden path(s) changed while pytest ran."
    ]
    lines.extend(f"  changed: {path}" for path in changed)
    lines.extend(f"  added: {path}" for path in added)
    lines.extend(f"  removed: {path}" for path in removed)
    lines.append(D6_REFUSAL)
    return "\n".join(lines)


def test_server_tests_exports_the_drift_sidecar_under_run_temp():
    text = _script()
    assert HOOK_SIDECAR_ENV in text
    assert "RUN_TEMP" in text
    export_lines = [line for line in text.splitlines() if HOOK_SIDECAR_ENV in line]
    assert export_lines, "the hook never names the sidecar env"
    assert any("export" in line for line in export_lines)


def test_the_exit_trap_reports_drift_after_progress_and_before_no_space():
    trap = next(line for line in _script().splitlines() if line.startswith("trap "))
    assert "progress_finish" in trap
    assert "report_package_tree_drift" in trap
    assert "report_scratch_space_on_failure" in trap
    assert "release_pytest_temp_root" in trap
    assert trap.index("progress_finish") < trap.index("report_package_tree_drift")
    assert trap.index("report_package_tree_drift") < trap.index("report_scratch_space_on_failure")
    assert trap.index("report_package_tree_drift") < trap.index("release_pytest_temp_root")


def test_pytest_invocation_lines_still_start_with_pytest():
    """Break: teeing pytest would hide the invocation-line pins."""
    calls = [
        line.strip()
        for line in _script().splitlines()
        if "pytest -x " in line and not line.strip().startswith("#")
    ]
    started = [line for line in calls if line.startswith("pytest ")]
    assert len(started) >= 2, calls


def test_a_sidecar_with_paths_prints_the_verbatim_d6_block(tmp_path):
    sidecar = tmp_path / "drift.txt"
    changed = "server/loregarden/services/capacity/capacity_run.py"
    added = "server/loregarden/_package_tree_drift_pin.py"
    removed = "server/loregarden/cli/__init__.py"
    sidecar.write_text(
        json.dumps({"changed": [changed], "added": [added], "removed": [removed]}) + "\n",
        encoding="utf-8",
    )
    result = _report(sidecar)
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert d6_block(changed=(changed,), added=(added,), removed=(removed,)) in output
    assert "changed after package_trees parsed" not in output
    assert "Restore a stable checkout and rerun pytest." not in output


def test_a_stable_or_missing_sidecar_prints_none_of_d6(tmp_path):
    missing = _report(tmp_path / "no-such-sidecar.txt")
    empty = tmp_path / "empty.txt"
    empty.write_text('{"changed":[],"added":[],"removed":[]}\n', encoding="utf-8")
    quiet = _report(empty)
    unset = _report(None)
    for result in (missing, quiet, unset):
        output = result.stdout + result.stderr
        assert "PACKAGE-TREE-MOVED:" not in output
        assert D6_REFUSAL not in output
        assert "could not read the package-tree drift sidecar" not in output


def test_an_unreadable_sidecar_prints_the_d6_warning(tmp_path):
    sidecar = tmp_path / "unreadable.txt"
    sidecar.write_text("not readable\n", encoding="utf-8")
    sidecar.chmod(0)
    try:
        result = _report(sidecar)
    finally:
        sidecar.chmod(stat.S_IRUSR | stat.S_IWUSR)
    output = result.stdout + result.stderr
    warning = (
        "server-tests: WARNING: could not read the package-tree drift sidecar "
        f"{sidecar}; the pytest failure above is unread for drift"
    )
    assert warning in output
    assert "PACKAGE-TREE-MOVED:" not in output
