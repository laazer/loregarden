"""Expect mode's own tests, run the way CI runs the server suite.

`.github/workflows/ci.yml` runs the shard as `pytest -q -n auto --dist
loadgroup`, and that is the one job that sets
`LOREGARDEN_EXPECT_OPTIONAL_TOOLS`. Under xdist every test executes in a worker
process, where `PYTEST_XDIST_WORKER` is set — and `unavailable_register`
deliberately changes behaviour there: `pytest_sessionfinish` returns before it
prints or escalates, and `_write_sidecar` writes a per-worker path. The modules
that exercise the register call those functions directly, inherit the ambient
worker variable, and so assert against the controller's behaviour while running
as a worker.

Serially they pass; the way CI invokes them they do not, which is the one
configuration AC1 and AC3 are about. This drives a real pytest so the failure is
the suite's own, not a reconstruction of it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]

#: The modules that exercise `unavailable_register` / `toolchain` directly.
MODULES = (
    "tests/test_optional_tool_expect_mode.py",
    "tests/test_could_not_run_messages.py",
)


@pytest.fixture
def ci_shaped_env() -> dict[str, str]:
    """CI's own environment for the pytest step, less this run's worker identity.

    Built in a fixture, not the test body: a broken environment must look like
    broken setup, not like the defect under test.
    """
    env = {key: value for key, value in os.environ.items() if key != "PYTEST_XDIST_WORKER"}
    env.pop("PYTEST_CURRENT_TEST", None)
    env["LOREGARDEN_EXPECT_OPTIONAL_TOOLS"] = "1"
    return env


@pytest.mark.slow(
    reason="Spawns a real pytest with -n 1 --dist loadgroup over two whole modules; "
    "the child run IS the test, and a reconstruction of it is what let this "
    "regression through twice. ~8.7s, nearly all of it the child's own collection."
)
def test_the_expect_mode_modules_pass_the_way_ci_runs_the_shard(ci_shaped_env):
    """CI red on landing: 10 of these fail under `-n`, 0 of them serially."""
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:randomly",
            "-n",
            "1",
            "--dist",
            "loadgroup",
            *MODULES,
        ],
        cwd=SERVER,
        env=ci_shaped_env,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert run.returncode == 0, (
        "the expect-mode modules fail under the xdist invocation CI uses:\n"
        + "\n".join(line for line in run.stdout.splitlines() if line.startswith("FAILED"))
    )
