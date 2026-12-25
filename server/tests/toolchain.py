"""A test that needs this checkout's toolchain fails without it; it never skips.

`client/node_modules`, the dev venv, and node, npm, uv and git on PATH are what
this repository requires to be worked on (AGENTS.md, lefthook.yml). A test that
skipped without them reported "201 passed, 54 skipped" in a fresh worktree, and
nothing in that line says a gate's coverage was gone. Some sites failed only
when `CI` was set, which pre-push sets but an agent running pytest by hand does
not. Fail with the command that fixes it instead.

Genuinely optional host tools (tmux, bash, ssh-keygen) still skip; they gate
features a machine may not have, not this checkout's setup. `need_optional_commands`
below is how a site asks for one, so a release context can set
`LOREGARDEN_EXPECT_OPTIONAL_TOOLS=1` and turn that skip into exit 69.
`test_no_toolchain_skips.py` keeps new skips on the REQUIRED list off the suite.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

CLIENT_MODULES = OWN_CHECKOUT_ROOT / "client" / "node_modules"
DEV_VENV = OWN_CHECKOUT_ROOT / "server" / ".venv"

NPM_CI = "run `npm ci` in client/"
UV_SYNC = "run `uv sync --extra dev` in server/"


def require_path(path: Path, fix: str) -> None:
    """Fail, naming ``fix``, unless ``path`` exists."""
    if not path.exists():
        pytest.fail(f"this test needs {path}; {fix}", pytrace=False)


def require_client_modules() -> None:
    require_path(CLIENT_MODULES, NPM_CI)


def require_dev_venv() -> None:
    require_path(DEV_VENV / "bin" / "ruff", UV_SYNC)


def require_commands(*names: str) -> None:
    """Fail unless every command in ``names`` is on PATH."""
    if missing := [name for name in names if shutil.which(name) is None]:
        pytest.fail(
            f"this test needs {', '.join(missing)} on PATH; this repository requires them",
            pytrace=False,
        )


#: Turns an optional host tool's absence from a skip into a run that could not
#: run (exit 69). Opt-in, because the tools below are genuinely optional on a
#: developer's machine; CI's `server-tests` job is the one context that demands
#: them, and each red there pages a person rather than an agent.
EXPECT_ENV = "LOREGARDEN_EXPECT_OPTIONAL_TOOLS"
#: The one value that declares. `judge_test_run.DECLARED` takes the opposite
#: choice for the opposite reason: there a stray value must not turn a
#: fail-closed guard OFF, so it reads as off; here a stray value must not
#: quietly stop demanding, so it raises.
EXPECT_DECLARED = "1"


class CouldNotRun(pytest.skip.Exception, Exception):
    """A site pytest records as skipped, which a test can still catch and inspect.

    `pytest.skip` raises `Skipped`, which derives from `BaseException` and so
    passes straight through `pytest.raises(Exception)` — a test of this helper
    would be reported skipped rather than run. Deriving from `Exception` too
    keeps pytest's skip machinery (`isinstance(exc, skip.Exception)`) while
    making the raise observable to the tests that pin this behaviour.
    """


#: Sites that could not run this process, in the order they were reached.
#: Process-wide, because a pytest run is a process; `unavailable_register`
#: reports it at session finish and `reset_could_not_run` clears it between tests.
_COULD_NOT_RUN: list[dict[str, str]] = []


def need_optional_commands(nodeid: str, *names: str, feature: str) -> None:
    """Skip ``nodeid``, and record that it could not run, unless every tool is on PATH.

    Deliberately blind to `EXPECT_ENV`: the escalation is applied TO this
    record at session finish, never instead of it. Failing here would write
    ``outcome="failed"`` into lore-eden's profile row, which is the row the
    skip report counts — so switching expect mode on would zero the number it
    exists to produce.

    One record per site, not per tool: a test that needed two tools is one test
    that did not run.
    """
    if not names:
        raise ValueError(f"{nodeid}: name at least one command, or demand nothing")
    if not feature:
        raise ValueError(f"{nodeid}: name the feature lost, which is what a person is told")
    missing = sorted(name for name in names if shutil.which(name) is None)
    if not missing:
        return
    tools = ", ".join(missing)
    _COULD_NOT_RUN.append({"nodeid": nodeid, "tool": tools, "feature": feature})
    raise CouldNotRun(
        f"could not run: {tools} is not on PATH, so {feature} was not checked",
        allow_module_level=False,
    )


def optional_command_path(name: str) -> str:
    """The absolute path of an optional host tool a fixture has already demanded.

    For a site that scrubs PATH before running the tool it is testing: the
    `needs_*` fixture decided whether the tool is there, and this only says
    where. It never decides, which is why it never records.
    """
    resolved = shutil.which(name)
    if resolved is None:
        raise RuntimeError(f"{name} is not on PATH; its needs_* fixture should have skipped first")
    return resolved


def could_not_run_records() -> tuple[dict[str, str], ...]:
    """Every site that could not run so far, oldest first."""
    return tuple(_COULD_NOT_RUN)


def reset_could_not_run() -> None:
    _COULD_NOT_RUN.clear()


def expect_optional_tools(environ: Mapping[str, str] | None = None) -> bool:
    """Whether this run demands the optional host tools be present.

    Absent and empty are off. Any other value raises rather than reading as
    off: an ignored tightening is invisible, where an ignored loosening is not.
    """
    value = (os.environ if environ is None else environ).get(EXPECT_ENV, "")
    if not value:
        return False
    if value != EXPECT_DECLARED:
        raise ValueError(
            f"{EXPECT_ENV}={value!r} is not a value this reads; "
            f"set it to {EXPECT_DECLARED!r} to demand the optional host tools, or unset it"
        )
    return True
