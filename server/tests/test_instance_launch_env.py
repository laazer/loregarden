"""A launched instance does not inherit the control plane's virtualenv (lg-carry-product-3529).

The control plane runs from `server/.venv`, and poetry and uv both honour an
already-activated `VIRTUAL_ENV` over the project's own, so loremaker's `api`
template booted Django on loregarden's interpreter and died on
`ModuleNotFoundError: lore_eden.capacity`. Two review lanes then spent six
rework rounds unable to photograph a surface that was never served.

Every assertion here is about the environment a child is given — the argv it is
spawned with, and what `printenv` reports from inside it — never about a log
line saying the launcher tried.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from lore_eden.instances import InstanceKind, LaunchSpec
from loregarden.config import settings
from loregarden.services.instance_launch_env import (
    ENV_BINARY,
    UNSET_FOR_FOREIGN_CHECKOUTS,
    child_environment,
    deactivating_prefix,
    foreign_path,
    own_checkout,
    without_control_plane_venv,
)
from loregarden.services.workspace_instance_templates import _DeactivatedVenv


@dataclass
class _Activated:
    """The environment a control-plane child inherits today."""

    venv: Path
    foreign_venv: Path

    def environ(self) -> dict[str, str]:
        return {
            "PATH": os.pathsep.join(
                [str(self.venv / "bin"), "/usr/bin", str(self.foreign_venv / "bin")]
            ),
            "VIRTUAL_ENV": str(self.venv),
            "PYTHONHOME": str(self.venv),
            "PYTHONPATH": str(self.venv / "lib"),
            "LOREGARDEN_DATABASE_URL": "sqlite:///kept",
        }


@pytest.fixture
def activated(tmp_path: Path) -> _Activated:
    return _Activated(venv=tmp_path / "control-plane", foreign_venv=tmp_path / "other-repo")


def _spec(cwd: Path, command: list[str] | None = None) -> LaunchSpec:
    return LaunchSpec(
        project="loremaker",
        name="api",
        kind=InstanceKind.SERVER,
        command=command or ["poetry", "--directory", "server", "run", "python", "manage.py"],
        cwd=cwd,
    )


def test_a_foreign_checkouts_command_unsets_the_three_activation_variables(activated) -> None:
    prefix = deactivating_prefix(activated.environ())

    assert prefix[0] == ENV_BINARY
    for name in UNSET_FOR_FOREIGN_CHECKOUTS:
        assert ["-u", name] == prefix[prefix.index(name) - 1 : prefix.index(name) + 1]


def test_the_control_planes_bin_leaves_path_and_the_foreign_repos_own_stays(activated) -> None:
    """Only ours comes off: the target repo's venv is how its toolchain resolves."""
    path = foreign_path(activated.environ())

    assert str(activated.venv / "bin") not in path.split(os.pathsep)
    assert str(activated.foreign_venv / "bin") in path.split(os.pathsep)
    assert "/usr/bin" in path.split(os.pathsep)


def test_a_foreign_spec_is_wrapped_and_its_own_command_is_kept_whole(tmp_path: Path) -> None:
    spec = _spec(tmp_path / "loremaker" / "server")

    wrapped = without_control_plane_venv(spec)

    assert wrapped.command[0] == ENV_BINARY
    assert wrapped.command[-6:] == spec.command
    assert wrapped.cwd == spec.cwd


def test_wrapping_twice_does_not_stack_prefixes(tmp_path: Path) -> None:
    once = without_control_plane_venv(_spec(tmp_path / "loremaker"))

    assert without_control_plane_venv(once).command == once.command


def test_loregardens_own_template_keeps_the_activation_it_runs_on() -> None:
    """AC4: the uv-run path inside this checkout is untouched."""
    inside = settings.repo_root / "server"
    assert own_checkout(inside)

    spec = _spec(inside, command=["uv", "run", "--project", str(inside), "uvicorn"])
    assert without_control_plane_venv(spec) is spec
    assert child_environment(inside, {"VIRTUAL_ENV": "/ve", "PATH": "/ve/bin"}) == {
        "VIRTUAL_ENV": "/ve",
        "PATH": "/ve/bin",
    }


def test_the_explicit_environment_both_review_paths_pass_drops_the_activation(
    tmp_path: Path, activated
) -> None:
    """AC3: `_prepare` and `_start` hand the same mapping, so they cannot drift."""
    env = child_environment(tmp_path / "loremaker", activated.environ())

    for name in UNSET_FOR_FOREIGN_CHECKOUTS:
        assert name not in env
    assert str(activated.venv / "bin") not in env["PATH"].split(os.pathsep)
    assert env["LOREGARDEN_DATABASE_URL"] == "sqlite:///kept"


def test_the_prefix_really_removes_them_from_a_spawned_process(activated) -> None:
    """The property is about the child's own environment, so ask the child."""
    argv = [*deactivating_prefix(activated.environ()), "/usr/bin/printenv"]

    result = subprocess.run(  # noqa: S603 - argv built above, no shell
        argv, capture_output=True, text=True, env=activated.environ(), check=False
    )

    names = {line.split("=", 1)[0] for line in result.stdout.splitlines() if "=" in line}
    assert not names & set(UNSET_FOR_FOREIGN_CHECKOUTS)
    assert str(activated.venv / "bin") not in result.stdout


def test_every_file_and_stored_template_is_built_through_the_wrapper(tmp_path: Path) -> None:
    """The chokepoint, not each call site: a new caller cannot get an un-wrapped one."""

    class _Inner:
        def describe(self):  # pragma: no cover - not the property under test
            raise AssertionError("describe should delegate, not be called here")

        def build(self, request, ctx):
            return _spec(tmp_path / "loremaker" / "server")

    wrapped = _DeactivatedVenv(_Inner()).build(request=None, ctx=None)

    assert wrapped.command[0] == ENV_BINARY
