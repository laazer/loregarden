"""Session drift: one report, fail the run, serial and xdist.

Pins artifact 8f4613ba and copy D5 in artifact bdb0ebe6. Nested runs parse the
live package, so each is marked slow. Live files are restored in `finally`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests import source_ast
from tests.package_tree_lock import SKIP_ENV
from tests.package_tree_lock import exclusive as package_tree_exclusive
from tests.repo_paths import OWN_CHECKOUT_ROOT

SERVER = OWN_CHECKOUT_ROOT / "server"
NESTED = SERVER / "tests" / "package_tree_drift_nested.py"
HOOK_SIDECAR_ENV = "LOREGARDEN_PACKAGE_DRIFT_FILE"
INHERITED = ("PYTEST_XDIST_WORKER", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST")
ADD_NAME = "_package_tree_drift_session_pin.py"
D5_REFUSAL = (
    "This pytest run is refused because the tree moved, not because a test found "
    "a code defect. Restore a stable checkout and rerun pytest."
)


def _repo_relative(path: Path) -> str:
    return path.resolve().relative_to(source_ast.PACKAGE.parent.parent).as_posix()


def _leaves() -> list[Path]:
    return sorted(path for path in source_ast.PACKAGE.rglob("*.py") if path.name != "__init__.py")


def d5_block(
    *, changed: tuple[str, ...] = (), added: tuple[str, ...] = (), removed: tuple[str, ...] = ()
) -> str:
    paths = (*changed, *added, *removed)
    lines = [
        "PACKAGE-TREE-MOVED: "
        f"{len(paths)} server/loregarden path(s) changed after package_trees parsed."
    ]
    lines.extend(f"  changed: {path}" for path in changed)
    lines.extend(f"  added: {path}" for path in added)
    lines.extend(f"  removed: {path}" for path in removed)
    lines.append(D5_REFUSAL)
    return "\n".join(lines)


@contextmanager
def _restored(*paths: Path) -> Iterator[None]:
    with package_tree_exclusive():
        snapshots = {path: path.read_bytes() if path.exists() else None for path in paths}
        try:
            yield
        finally:
            for path, content in snapshots.items():
                if content is None:
                    if path.exists():
                        path.unlink()
                elif not path.exists() or path.read_bytes() != content:
                    path.write_bytes(content)


def _nested_env(*, skip_lock: bool = False, **extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in INHERITED}
    env.pop(HOOK_SIDECAR_ENV, None)
    if skip_lock:
        env[SKIP_ENV] = "1"
    env.update(extra)
    return env


def _run_nested(*, workers: str | None, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(NESTED)]
    if workers is not None:
        command.extend(["-n", workers, "--dist", "loadgroup"])
    return subprocess.run(
        command,
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _combined(run: subprocess.CompletedProcess[str]) -> str:
    return run.stdout + run.stderr


@pytest.mark.slow(
    reason="Nested serial pytest parses the live package (~2s session) so the "
    "session check can refuse a rewrite after every nested test passed."
)
@pytest.mark.xdist_group("package_tree_live_drift")
def test_a_serial_nested_run_fails_after_a_rewrite_even_when_tests_passed(tmp_path):
    """AC4 serial: drift fails the run when every nested test passed."""
    target = _leaves()[-1]
    sidecar = tmp_path / "hook-sidecar.json"
    env = _nested_env(
        skip_lock=True,
        LOREGARDEN_DRIFT_PIN_ACTION="rewrite",
        LOREGARDEN_DRIFT_PIN_REWRITE=str(target),
        **{HOOK_SIDECAR_ENV: str(sidecar)},
    )
    with _restored(target):
        run = _run_nested(workers=None, env=env)
    output = _combined(run)
    expected = d5_block(changed=(_repo_relative(target),))
    assert run.returncode != 0, output
    assert expected in output
    assert output.count("PACKAGE-TREE-MOVED:") == 1
    assert "  added:" not in output
    assert "  removed:" not in output
    written = sidecar.read_text(encoding="utf-8")
    assert _repo_relative(target) in written


@pytest.mark.slow(
    reason="Nested pytest -n 2 is the AC4 pin: a worker setting session.exitstatus "
    "does not fail xdist, so this run is the one that catches that hole. ~package parse."
)
@pytest.mark.xdist_group("package_tree_live_drift")
def test_an_xdist_nested_run_fails_after_a_rewrite_even_when_tests_passed(tmp_path):
    """AC4 xdist: controller unions worker reports and fails the run."""
    target = _leaves()[-1]
    sidecar = tmp_path / "outer-sidecar.txt"
    sidecar.write_text("outer must stay unread by the nested run\n", encoding="utf-8")
    env = _nested_env(
        skip_lock=True,
        LOREGARDEN_DRIFT_PIN_ACTION="rewrite",
        LOREGARDEN_DRIFT_PIN_REWRITE=str(target),
    )
    with _restored(target):
        run = _run_nested(workers="2", env=env)
    output = _combined(run)
    expected = d5_block(changed=(_repo_relative(target),))
    assert run.returncode != 0, output
    assert expected in output
    assert output.count("PACKAGE-TREE-MOVED:") == 1
    assert sidecar.read_text(encoding="utf-8") == "outer must stay unread by the nested run\n"


@pytest.mark.slow(reason="Nested pytest session parse of the live package.")
@pytest.mark.xdist_group("package_tree_live_drift")
def test_the_session_report_groups_changed_added_then_removed():
    """AC3: every drifted path, grouped changed, added, then removed, each group sorted."""
    rewritten, rewritten_too, removed = _leaves()[-1], _leaves()[-3], _leaves()[-2]
    added = source_ast.PACKAGE / ADD_NAME
    env = _nested_env(
        skip_lock=True,
        LOREGARDEN_DRIFT_PIN_ACTION="mixed",
        LOREGARDEN_DRIFT_PIN_REWRITE=str(rewritten),
        LOREGARDEN_DRIFT_PIN_REWRITE_TOO=str(rewritten_too),
        LOREGARDEN_DRIFT_PIN_ADD=str(added),
        LOREGARDEN_DRIFT_PIN_REMOVE=str(removed),
    )
    with _restored(rewritten, rewritten_too, added, removed):
        # The remove pin needs the path in the nested snapshot, so it is written
        # back by _restored from the bytes captured here; it already exists.
        run = _run_nested(workers=None, env=env)
    output = _combined(run)
    changed = tuple(sorted((_repo_relative(rewritten), _repo_relative(rewritten_too))))
    expected = d5_block(
        changed=changed,
        added=(_repo_relative(added),),
        removed=(_repo_relative(removed),),
    )
    assert run.returncode != 0, output
    assert expected in output
    assert "  changed:" in output
    assert output.index("  changed:") < output.index("  added:") < output.index("  removed:")
    first, second = (f"  changed: {path}" for path in changed)
    assert output.index(first) < output.index(second)


@pytest.mark.slow(reason="Nested pytest session parse of the live package.")
@pytest.mark.xdist_group("package_tree_live_drift")
def test_mtime_only_does_not_fail_the_session_or_print_d5():
    """mtime-only is not drift."""
    target = _leaves()[-1]
    env = _nested_env(
        skip_lock=True,
        LOREGARDEN_DRIFT_PIN_ACTION="mtime",
        LOREGARDEN_DRIFT_PIN_REWRITE=str(target),
    )
    with _restored(target):
        run = _run_nested(workers=None, env=env)
    output = _combined(run)
    assert run.returncode == 0, output
    assert "PACKAGE-TREE-MOVED:" not in output
    assert D5_REFUSAL not in output


@pytest.mark.slow(reason="Nested pytest; this run never requests package_trees.")
@pytest.mark.xdist_group("package_tree_live_drift")
def test_a_worker_that_never_requested_package_trees_ignores_drift():
    """A run that never parsed the package prints nothing and does not fail for drift."""
    target = _leaves()[-1]
    original = target.read_bytes()
    env = _nested_env(skip_lock=True, LOREGARDEN_DRIFT_PIN_SKIP_PACKAGE="1")
    with package_tree_exclusive():
        try:
            target.write_bytes(original + b"\n# package-tree-drift pin\n")
            run = _run_nested(workers=None, env=env)
        finally:
            target.write_bytes(original)
    output = _combined(run)
    assert run.returncode == 0, output
    assert "PACKAGE-TREE-MOVED:" not in output


@pytest.mark.slow(reason="Nested pytest on a stable tree.")
def test_a_stable_nested_run_prints_no_d5():
    """AC6: a stable tree prints none of the D5 lines."""
    run = _run_nested(workers=None, env=_nested_env())
    output = _combined(run)
    assert run.returncode == 0, output
    assert "PACKAGE-TREE-MOVED:" not in output
    assert "changed after package_trees parsed" not in output
    assert D5_REFUSAL not in output


def test_conftest_still_registers_the_could_not_run_sessionfinish():
    """Break: replacing pytest_sessionfinish drops unavailable_register."""
    text = (SERVER / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "pytest_sessionfinish" in text
    assert "unavailable_register" in text
