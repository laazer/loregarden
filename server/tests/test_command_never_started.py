"""A verify command whose own program never loaded is UNAVAILABLE, not a failing suite.

lg-build-verification-2758: an unfinished install left `client/node_modules`
without jest, node exited 1 with "Cannot find module '.../node_modules/.bin/jest'",
and the receipt said "the tests failed". The outputs below are what node, Python
and uv print when the program a command names is absent, captured from each.
The code under test failing an import of its own stays FAILED: that is the
ticket's to fix.
"""

from __future__ import annotations

import shlex
import sys

import pytest
from loregarden.models.domain import DockerFootprint, GateOutcome
from loregarden.services.command_never_started import never_started
from loregarden.services.land_verification import run_verify_command

#: (command, what it printed): the runner itself could not load.
NEVER_STARTED = {
    "node's installed binary": (
        "npm --prefix client test -- --ci",
        "node:internal/modules/cjs/loader:1228\n  throw err;\n  ^\n\n"
        "Error: Cannot find module "
        "'/private/var/folders/x/loregarden-land-verify-objqewpu/tree/client/node_modules/.bin/jest'\n"
        "    at Module._resolveFilename (node:internal/modules/cjs/loader:1225:15)\n"
        "  code: 'MODULE_NOT_FOUND',\n  requireStack: []\n",
    ),
    "python's -m module": (
        "python -m pytest -q",
        "/Users/someone/tree/server/.venv/bin/python: No module named pytest\n",
    ),
    "a versioned interpreter's -m module": (
        "python3.11 -m pytest",
        "/opt/homebrew/bin/python3.11: No module named pytest\n",
    ),
    "uv's program": (
        "uv run pytest",
        "error: Failed to spawn: `pytest`\n  Caused by: No such file or directory (os error 2)\n",
    ),
}

#: (command, what it printed): the suite ran, and the code's own import failed.
CODE_FAILED = {
    "a test's quoted import": (
        "python -m pytest -q",
        "E   ModuleNotFoundError: No module named 'loregarden.gone'\n1 failed\n",
    ),
    "a test asserting on the phrase": (
        "python -m pytest -q",
        "E   AssertionError: assert 'x' == 'No module named pytest'\n1 failed\n",
    ),
    "a test's captured output naming the runner": (
        "python -m pytest -q",
        "----- Captured stderr call -----\nchild said: No module named pytest\n1 failed\n",
    ),
    "a package the code requires": (
        "npm test",
        "Error: Cannot find module 'lodash'\nRequire stack:\n- /tree/src/index.js\n",
    ),
    "a file the code requires": (
        "npm test",
        "Error: Cannot find module '/tree/src/removed.js'\n",
    ),
    "another module than the runner": (
        "python -m pytest",
        "/usr/bin/python: No module named coverage\n",
    ),
}


@pytest.mark.parametrize("case", list(NEVER_STARTED))
def test_a_runner_that_could_not_load_is_named(case):
    command, output = NEVER_STARTED[case]

    assert never_started(shlex.split(command), output)


@pytest.mark.parametrize("case", list(CODE_FAILED))
def test_the_codes_own_failed_import_is_not_the_machines(case):
    command, output = CODE_FAILED[case]

    assert never_started(shlex.split(command), output) is None


def test_a_verify_command_whose_module_is_absent_never_ran(tmp_path):
    # End to end on a real interpreter: exit 1, and no test ran.
    command = f"{shlex.quote(sys.executable)} -m loregarden_no_such_runner_2758"

    outcome = run_verify_command(command, tmp_path, footprint=DockerFootprint.NONE)

    assert outcome.exit_code == 1
    assert outcome.outcome is GateOutcome.UNAVAILABLE
    assert "loregarden_no_such_runner_2758" in outcome.detail
    assert "no test ran" in outcome.detail


def test_a_suite_whose_code_fails_to_import_still_failed(tmp_path):
    # Control: the same exit from code the suite did load is the ticket's.
    (tmp_path / "suite.py").write_text("import loregarden_no_such_dependency_2758\n")
    command = f"{shlex.quote(sys.executable)} suite.py"

    outcome = run_verify_command(command, tmp_path, footprint=DockerFootprint.NONE)

    assert outcome.exit_code == 1
    assert outcome.outcome is GateOutcome.FAILED
