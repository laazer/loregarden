"""Criterion 9: live drift pins plus another package_trees module stay quiet under xdist.

The live pins rewrite the checkout. Under `-n` a sibling worker that requested
`package_trees` can census or sessionfinish while a pin still holds the rewrite,
and the run fails PACKAGE-TREE-MOVED on a checkout nobody else edited.
`xdist_group` keeps the pins on one worker and does not stop that sibling.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from tests import source_ast
from tests.repo_paths import OWN_CHECKOUT_ROOT

SERVER = OWN_CHECKOUT_ROOT / "server"
LIVE_PINS = ("tests/test_source_ast.py", "tests/test_package_tree_drift.py")
SIBLING = "tests/test_provenance.py"
INHERITED = ("PYTEST_XDIST_WORKER", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST")
HOOK_SIDECAR_ENV = "LOREGARDEN_PACKAGE_DRIFT_FILE"


def _package_texts() -> dict[str, str]:
    return {
        source_ast.repo_relative_posix(path): path.read_text(encoding="utf-8")
        for path in sorted(source_ast.PACKAGE.rglob("*.py"))
    }


def _nested_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key not in INHERITED}
    env.pop(HOOK_SIDECAR_ENV, None)
    return env


@pytest.mark.slow(
    reason="Nested pytest -n of the live drift pins plus a sibling package_trees "
    "module; the child run is the criterion, including each pin's own nested parse."
)
def test_live_drift_pins_with_a_sibling_package_trees_module_stay_quiet_under_xdist():
    """AC9: overlap under -n exits 0, prints no PACKAGE-TREE-MOVED, restores the tree."""
    before = _package_texts()
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-n",
            "2",
            "--dist",
            "loadgroup",
            *LIVE_PINS,
            SIBLING,
        ],
        cwd=SERVER,
        env=_nested_env(),
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    output = run.stdout + run.stderr
    after = _package_texts()
    assert after == before, "the overlap run left server/loregarden changed"
    assert run.returncode == 0, output
    assert "PACKAGE-TREE-MOVED" not in output
