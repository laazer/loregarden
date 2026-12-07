"""The transition gate type-checks a stage's change: mypy and the client's tsc.

mypy ran only at pre-commit, on lefthook's staged list. A stage's edits are
uncommitted when the transition gate fires, or already committed by the stage,
so neither list names them, and review agents type-checked by hand: 189 of 916
review-class runs in the 30 days to 2026-12-07 ran mypy or `tsc -b` themselves,
and one type error still reached review.

Each test runs a script the way the orchestration profile does: from this
checkout's `.lefthook/scripts`, against another repository named by `--repo`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from loregarden.services.orchestration_profile import OrchestrationProfile
from ruamel.yaml import YAML
from tests.repo_paths import REPO_ROOT
from tests.repo_templates import from_template
from tests.toolchain import CLIENT_MODULES, UV_SYNC, require_client_modules, require_path

_SCRIPT = REPO_ROOT / ".lefthook" / "scripts" / "mypy-changed.sh"
_VENV = REPO_ROOT / "server" / ".venv"
EX_UNAVAILABLE = 69

BAD_MODULE = 'def answer() -> int:\n    return "not an int"\n'
GOOD_MODULE = "def answer() -> int:\n    return 42\n"


def _env(path: str | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    if path is not None:
        env["PATH"] = path
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_env())


def _build_repo(repo: Path) -> None:
    (repo / "server" / "pkg").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "server" / "pyproject.toml", repo / "server" / "pyproject.toml")
    (repo / "server" / "pkg" / "__init__.py").write_text("")
    (repo / ".gitignore").write_text("server/.venv\n")
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "ticket")


@pytest.fixture
def bare_repo(tmp_path: Path) -> Path:
    """A ticket worktree's shape: server/ with its pyproject, no environment of its own."""
    return from_template(tmp_path / "repo", "mypy_transition_gate_repo", _build_repo)


@pytest.fixture
def repo(bare_repo: Path) -> Path:
    """The same, with server/.venv linked to this checkout's (which has mypy)."""
    require_path(_VENV / "bin" / "python", UV_SYNC)
    (bare_repo / "server" / ".venv").symlink_to(_VENV)
    return bare_repo


def _gate(repo: Path, path: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_SCRIPT), "--repo", str(repo), "--scope", "worktree"],
        capture_output=True,
        text=True,
        env=_env(path),
        timeout=300,
    )


def _out(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def test_a_type_error_in_an_uncommitted_file_fails_the_gate(repo: Path) -> None:
    (repo / "server" / "pkg" / "planted.py").write_text(BAD_MODULE)

    result = _gate(repo)

    assert result.returncode == 1, _out(result)
    assert "pkg/planted.py:2: error:" in _out(result), _out(result)
    assert "[return-value]" in _out(result), _out(result)


def test_a_type_error_the_stage_already_committed_fails_the_gate(repo: Path) -> None:
    """Clean tree, change only in branch history: the merge base, not the index."""
    (repo / "server" / "pkg" / "planted.py").write_text(BAD_MODULE)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "stage")

    result = _gate(repo)

    assert result.returncode == 1, _out(result)
    assert "pkg/planted.py:2: error:" in _out(result), _out(result)


def test_a_clean_change_passes_and_says_what_it_checked(repo: Path) -> None:
    (repo / "server" / "pkg" / "planted.py").write_text(GOOD_MODULE)

    result = _gate(repo)

    assert result.returncode == 0, _out(result)
    assert "mypy on 1 changed file(s)" in _out(result), _out(result)


def test_an_empty_change_passes_and_says_there_was_nothing(repo: Path) -> None:
    result = _gate(repo)

    assert result.returncode == 0, _out(result)
    assert "nothing to type-check" in _out(result), _out(result)


def test_tests_and_migrations_are_not_type_checked(repo: Path) -> None:
    """The same skip list as pre-commit."""
    (repo / "server" / "tests").mkdir()
    (repo / "server" / "tests" / "test_planted.py").write_text(BAD_MODULE)
    (repo / "server" / "pkg" / "migrations_0001.py").write_text(BAD_MODULE)

    result = _gate(repo)

    assert result.returncode == 0, _out(result)
    assert "nothing to type-check" in _out(result), _out(result)


def test_no_environment_to_run_mypy_in_is_unavailable_not_a_pass(bare_repo: Path) -> None:
    """No server/.venv in the checked repository and no uv: a person's problem (69)."""
    (bare_repo / "server" / "pkg" / "planted.py").write_text(BAD_MODULE)

    result = _gate(bare_repo, path="/usr/bin:/bin")

    assert result.returncode == EX_UNAVAILABLE, _out(result)
    assert "mypy could not run" in _out(result), _out(result)


# --------------------------------------------------------------------------- #
# client-typecheck.sh: the client, as `tsc -b` checks it, with no shared state
# --------------------------------------------------------------------------- #

_TSC_SCRIPT = REPO_ROOT / ".lefthook" / "scripts" / "client-typecheck.sh"
_PROFILE = REPO_ROOT / "agent_context" / "orchestration" / "loregarden.yaml"

#: A small client shaped like the real one: a solution tsconfig referencing an
#: app and a node config. The app config asks for incremental build info at a
#: path the test can watch, so the gate's `--incremental false` is observable.
_TSCONFIG_APP = (
    '{"compilerOptions": {"strict": true, "noEmit": true, "skipLibCheck": true,'
    ' "incremental": true, "tsBuildInfoFile": "./.tmp/app.tsbuildinfo"},'
    ' "include": ["src"]}'
)
_TSCONFIG_NODE = (
    '{"compilerOptions": {"strict": true, "noEmit": true, "skipLibCheck": true},'
    ' "files": ["vite.config.ts"]}'
)
_TSCONFIG = (
    '{"files": [], "references":'
    ' [{"path": "./tsconfig.app.json"}, {"path": "./tsconfig.node.json"}]}'
)


@pytest.fixture
def client_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    client = repo / "client"
    (client / "src").mkdir(parents=True)
    (client / "tsconfig.json").write_text(_TSCONFIG)
    (client / "tsconfig.app.json").write_text(_TSCONFIG_APP)
    (client / "tsconfig.node.json").write_text(_TSCONFIG_NODE)
    (client / "vite.config.ts").write_text("export const port: number = 5173;\n")
    (client / "src" / "main.ts").write_text("export const n: number = 1;\n")
    return repo


def _link_client_modules(repo: Path) -> None:
    """A ticket worktree's shape: node_modules is a link to the parent's."""
    require_client_modules()
    (repo / "client" / "node_modules").symlink_to(CLIENT_MODULES)


def _tsc_gate(repo: Path, path: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_TSC_SCRIPT), "--repo", str(repo), "--scope", "worktree"],
        capture_output=True,
        text=True,
        env=_env(path),
        timeout=300,
    )


def test_a_client_type_error_fails_the_gate_with_tscs_location(client_repo: Path) -> None:
    _link_client_modules(client_repo)
    (client_repo / "client" / "src" / "planted.ts").write_text('export const n: number = "x";\n')

    result = _tsc_gate(client_repo)

    assert result.returncode not in (0, EX_UNAVAILABLE), _out(result)
    assert "src/planted.ts(1,14): error TS2322" in _out(result), _out(result)


def test_both_referenced_configs_are_checked(client_repo: Path) -> None:
    """An error only the node config reaches still fails the gate."""
    _link_client_modules(client_repo)
    (client_repo / "client" / "vite.config.ts").write_text('export const port: number = "x";\n')

    result = _tsc_gate(client_repo)

    assert result.returncode not in (0, EX_UNAVAILABLE), _out(result)
    assert "vite.config.ts(1,14): error TS2322" in _out(result), _out(result)


def test_a_clean_client_passes_and_writes_no_build_info(client_repo: Path) -> None:
    """No incremental state: nothing a later run, in this tree or another, could trust."""
    _link_client_modules(client_repo)

    result = _tsc_gate(client_repo)

    assert result.returncode == 0, _out(result)
    assert not (client_repo / "client" / ".tmp").exists(), _out(result)


def test_no_client_toolchain_is_unavailable_not_a_type_error(client_repo: Path) -> None:
    (client_repo / "client" / "src" / "planted.ts").write_text('export const n: number = "x";\n')

    result = _tsc_gate(client_repo)

    assert result.returncode == EX_UNAVAILABLE, _out(result)
    assert "tsc could not run" in _out(result), _out(result)


def test_the_gate_checks_every_config_the_solution_references() -> None:
    """CONFIGS in the script is the list client/tsconfig.json references."""
    solution = json.loads((REPO_ROOT / "client" / "tsconfig.json").read_text())
    referenced = [Path(ref["path"]).name for ref in solution["references"]]
    configs = re.search(r"^CONFIGS=\((.*)\)$", _TSC_SCRIPT.read_text(), re.M)
    assert configs is not None
    assert configs.group(1).split() == referenced


def test_the_loregarden_profile_runs_both_type_checks_at_every_transition() -> None:
    profile = OrchestrationProfile.model_validate(YAML(typ="safe").load(_PROFILE))
    commands = profile.gates.commands
    assert any("mypy-changed.sh" in c and "--scope worktree" in c for c in commands), commands
    assert any("client-typecheck.sh" in c and "{workspace_root}" in c for c in commands), commands
