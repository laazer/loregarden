"""The workspace installer queues each pre-push command for host capacity.

Text surgery on another repo's lefthook.yml: each command's `run:` is prefixed
with capacity-run.sh and nothing else of the file moves, a lefthook `timeout:`
(which would count time in line) moves to `--run-timeout`, and a `run:` whose
meaning a prefix could change is refused, named, and left alone.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from tests.repo_paths import REPO_ROOT

_SCRIPTS = REPO_ROOT / "scripts"


def _load(name: str):
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # A dataclass looks its module up in sys.modules while it is being built.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


wrap = _load("workspace_prepush_wrap")
installer = _load("install_workspace_hooks")

LG = Path("/opt/loregarden")
WRAPPER = f"bash {LG}/.lefthook/scripts/capacity-run.sh"

CONFIG = """\
pre-commit:
  commands:
    lint:
      run: echo lint

pre-push:
  parallel: false
  commands:
    godot-tests:
      name: Godot test suite
      glob: "**/*.gd"
      run: task hooks:godot
      timeout: "10m"
    py-tests:
      run: bash .lefthook/scripts/py-tests.sh {push_files}
      # trailing comment inside the entry
    chained:
      run: ruff check && pytest

post-merge:
  commands:
    deps:
      run: task deps
"""


def _wrap(text: str = CONFIG, slug: str = "blobert"):
    return wrap.wrap_prepush(text.splitlines(), loregarden_root=LG, slug=slug)


def _commands(lines: list[str]) -> dict:
    return yaml.safe_load("\n".join(lines))["pre-push"]["commands"]


def test_each_command_runs_its_own_command_behind_the_queue_by_its_name() -> None:
    result = _wrap()
    commands = _commands(result.lines)

    assert commands["py-tests"]["run"] == (
        f'{WRAPPER} "pre-push py-tests" --workspace blobert --push-command py-tests '
        "-- bash .lefthook/scripts/py-tests.sh {push_files}"
    )
    assert result.changed == ["godot-tests", "py-tests"]
    # Everything else is the workspace's, untouched.
    assert commands["godot-tests"]["glob"] == "**/*.gd"
    parsed = yaml.safe_load("\n".join(result.lines))
    assert parsed["pre-commit"]["commands"]["lint"]["run"] == "echo lint"
    assert parsed["post-merge"]["commands"]["deps"]["run"] == "task deps"


def test_a_hook_timeout_moves_to_the_run_timeout_so_time_in_line_never_counts() -> None:
    commands = _commands(_wrap().lines)

    godot = commands["godot-tests"]
    assert "timeout" not in godot
    assert "--push-command godot-tests --run-timeout 600 -- task hooks:godot" in godot["run"]


def test_a_command_with_shell_syntax_is_refused_and_left_as_it_was() -> None:
    result = _wrap()

    assert _commands(result.lines)["chained"]["run"] == "ruff check && pytest"
    assert len(result.refused) == 1 and result.refused[0].startswith("chained: shell syntax")


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        ("|\n        task a\n        task b", "block or quoted"),
        ('"task a"', "block or quoted"),
        ("FOO=1 task a", "shell syntax"),
        ("task a | tee out", "shell syntax"),
        ("task a > out", "shell syntax"),
        ("echo $(date)", "shell syntax"),
    ],
)
def test_a_run_a_prefix_could_change_the_meaning_of_is_refused(run: str, reason: str) -> None:
    text = f"pre-push:\n  commands:\n    x:\n      run: {run}\n"
    result = _wrap(text)
    assert result.lines == text.splitlines()
    assert result.refused and reason in result.refused[0]


def test_a_flow_style_entry_is_named_not_skipped_silently() -> None:
    text = "pre-push:\n  commands:\n    x: {run: task a}\n    y:\n      run: task b\n"
    result = _wrap(text)
    assert result.changed == ["y"]
    assert any("flow-style" in reason for reason in result.refused)


def test_wrapping_twice_changes_nothing() -> None:
    once = _wrap()
    twice = _wrap("\n".join(once.lines) + "\n")
    assert twice.lines == once.lines
    assert twice.changed == []


def test_a_moved_checkout_re_points_every_command_and_keeps_its_timeout() -> None:
    once = "\n".join(_wrap().lines) + "\n"
    moved = wrap.wrap_prepush(once.splitlines(), loregarden_root=Path("/srv/lg"), slug="blobert")

    commands = _commands(moved.lines)
    assert moved.changed == ["godot-tests", "py-tests"]
    assert commands["godot-tests"]["run"].startswith(
        "bash /srv/lg/.lefthook/scripts/capacity-run.sh"
    )
    assert "--run-timeout 600 -- task hooks:godot" in commands["godot-tests"]["run"]
    # One managed comment above each run:, not one per install.
    assert sum(line.strip() == wrap.MANAGED_COMMENT for line in moved.lines) == 2


def test_no_pre_push_commands_map_is_nothing_to_wrap() -> None:
    result = _wrap("pre-commit:\n  commands:\n    a:\n      run: x\n")
    assert result.skipped and result.changed == []


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("600s", 600), ('"10m"', 600), ("1h30m", 5400), ("1.5s", 2), ("90", None), ("soon", None)],
)
def test_durations(value: str, seconds: int | None) -> None:
    assert wrap.duration_seconds(value) == seconds


# -- through the installer -----------------------------------------------------


def _install(config: Path, *, slug: str, check: bool = False) -> int:
    argv = ["--config", str(config), "--loregarden-root", str(REPO_ROOT), "--slug", slug]
    saved = sys.argv
    sys.argv = ["install_workspace_hooks.py", *argv, *(["--check"] if check else [])]
    try:
        return installer.main()
    finally:
        sys.argv = saved


SIMPLE = """\
pre-commit:
  commands:
    lint:
      run: echo lint

pre-push:
  commands:
    tests:
      run: task test
"""


def test_check_reports_pre_push_drift_and_install_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "lefthook.yml"
    config.write_text(SIMPLE)

    assert _install(config, slug="lore-eden", check=True) == 1
    assert "outdated:" in capsys.readouterr().out and config.read_text() == SIMPLE

    assert _install(config, slug="lore-eden") == 0
    installed = config.read_text()
    assert "--workspace lore-eden --push-command tests -- task test" in installed

    assert _install(config, slug="lore-eden", check=True) == 0
    assert _install(config, slug="lore-eden") == 0
    assert config.read_text() == installed


def test_a_repo_with_lore_edens_gates_still_has_its_pre_push_queued(tmp_path: Path) -> None:
    config = tmp_path / "lefthook.yml"
    config.write_text(
        SIMPLE.replace("    lint:\n", f"    {installer.LORE_EDEN_BEGIN_MARKER}\n    lint:\n")
    )
    assert _install(config, slug="loremaker") == 0
    assert "--push-command tests" in config.read_text()


def test_an_unwrappable_command_fails_the_install_naming_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "lefthook.yml"
    config.write_text(SIMPLE + "    chained:\n      run: a && b\n")
    assert _install(config, slug="blobert") == 1
    assert "unwrappable:" in capsys.readouterr().err
    assert "--push-command tests" in config.read_text()  # the rest still went in


def test_the_shell_installer_finds_the_slug_of_a_throwaway_worktree(tmp_path: Path) -> None:
    """`task workspace:hooks:pr` installs into a throwaway worktree, not the workspace root."""
    repo = tmp_path / "blobert"
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    identity = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, env=env)
    worktree = tmp_path / "throwaway"
    subprocess.run(["git", "worktree", "add", "-q", str(worktree)], cwd=repo, check=True, env=env)
    (worktree / "lefthook.yml").write_text(SIMPLE)
    listing = tmp_path / "list.py"
    listing.write_text(f"print('blobert\\t{repo}')\n")
    script = (REPO_ROOT / "scripts" / "install-workspace-hooks.sh").read_text()
    slug_for = script[
        script.index("slug_for() {") : script.index("\n}\n", script.index("slug_for() {")) + 3
    ]

    out = subprocess.run(
        ["bash", "-c", f'listing="$(python3 {listing})"\n{slug_for}\nslug_for "{worktree}"'],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert out.stdout.strip() == "blobert"
