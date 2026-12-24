"""A file named in `SHARED_BUILDS` runs whole on one xdist worker, so its build happens once.

Exercised on real pytest runs over fixture files, in a subprocess: scheduling is
the xdist controller's, which a run can only observe from outside itself.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.shared_builds import PROD_SHAPE_FIXTURES, SHARED_BUILDS

SERVER = REPO_ROOT / "server"

FIXTURE_CONFTEST = """
import os
from tests import shared_builds


def pytest_configure(config):
    groups = {"one-build": {"test_shared.py"}} if os.environ.get("GROUPED") else {}
    shared_builds.register(config, groups)
"""

#: A module fixture that records each build, and tests that record their worker.
FIXTURE_SHARED = """
import os
import time
from pathlib import Path

import pytest

OUT = Path(os.environ["OUT"])


@pytest.fixture(scope="module")
def expensive_build():
    (OUT / f"build-{os.getpid()}-{time.monotonic_ns()}").write_text("")
    time.sleep(0.3)


@pytest.mark.parametrize("n", range(8))
def test_reads_the_build(expensive_build, n):
    (OUT / f"ran-{n}").write_text(os.environ.get("PYTEST_XDIST_WORKER", "none"))
"""

FIXTURE_OTHER = """
import time

import pytest


@pytest.mark.parametrize("n", range(8))
def test_elsewhere(n):
    time.sleep(0.05)
"""

FIXTURE_UNLISTED_BUILDER = """
import pytest


@pytest.fixture(name="prod_shape_template")
def prod_shape_template_fixture():
    return None


def test_builds_the_scenario_outside_the_list(prod_shape_template):
    pass
"""


def _run(root: Path, *, grouped: bool, args: tuple[str, ...]) -> tuple[Path, str, int]:
    (root / "conftest.py").write_text(FIXTURE_CONFTEST)
    (root / "test_shared.py").write_text(FIXTURE_SHARED)
    (root / "test_other.py").write_text(FIXTURE_OTHER)
    out = root / "out"
    out.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in {"MUTANT_UNDER_TEST", "CI"}}
    env.update(PYTHONPATH=str(SERVER), OUT=str(out))
    if grouped:
        env["GROUPED"] = "1"
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args, "--rootdir", str(root)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return out, run.stdout + run.stderr, run.returncode


#: ``load`` is what a local run uses; ``loadgroup`` is what CI's shards run.
DIST_MODES = ("load", "loadgroup")


@pytest.fixture(scope="module", params=DIST_MODES)
def grouped(request, tmp_path_factory) -> tuple[Path, str, int]:
    root = tmp_path_factory.mktemp(f"grouped-{request.param}")
    return _run(root, grouped=True, args=("-n", "2", "--dist", request.param, str(root)))


def test_a_listed_file_is_built_once_and_runs_on_one_worker(grouped):
    out, output, code = grouped

    assert code == 0, output
    assert len(list(out.glob("build-*"))) == 1, output
    workers = {path.read_text() for path in out.glob("ran-*")}
    assert len(list(out.glob("ran-*"))) == 8
    assert len(workers) == 1 and workers != {"none"}, workers


@pytest.mark.parametrize("dist", DIST_MODES)
def test_an_unlisted_file_is_handed_out_test_by_test(tmp_path, dist):
    """The control: without the group the same file is built on both workers,
    so the test above is measuring the scheduler and not a lucky hand-out."""
    out, output, code = _run(
        tmp_path, grouped=False, args=("-n", "2", "--dist", dist, str(tmp_path))
    )

    assert code == 0, output
    assert len(list(out.glob("build-*"))) == 2, output


def test_a_file_that_builds_the_scenario_unlisted_fails_collection(tmp_path):
    (tmp_path / "test_unlisted.py").write_text(FIXTURE_UNLISTED_BUILDER)

    _, output, code = _run(tmp_path, grouped=True, args=("-p", "no:xdist", str(tmp_path)))

    assert code == pytest.ExitCode.USAGE_ERROR, output
    assert "not in tests/shared_builds.py's SHARED_BUILDS" in output
    assert "test_unlisted.py" in output


@pytest.mark.parametrize("path", sorted(path for paths in SHARED_BUILDS.values() for path in paths))
def test_every_listed_file_exists(path):
    """A renamed file would leave its old name here, grouping nothing."""
    assert (SERVER / path).is_file()


def test_the_scenario_fixtures_are_the_ones_conftest_defines():
    conftest = (SERVER / "tests" / "conftest.py").read_text(encoding="utf-8")

    assert 'name="prod_shape_template"' in conftest
    assert PROD_SHAPE_FIXTURES >= {"prod_shape_template"}
