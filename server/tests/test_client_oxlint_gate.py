"""The transition gate lints the client through a wrapper that tells "no linter" from lint errors.

The profile ran `cd client && npx --no-install oxlint .`. With no
client/node_modules, npx prints "npx canceled due to missing packages" and exits
1, which the runner reads as lint errors and hands to the stage's agent, though
the cause is the machine and no edit can fix it. `client-oxlint.sh` runs the
checkout's own oxlint and exits 69 without one, so the runner parks it as
UNAVAILABLE for a person.

Each script test runs the script the way the profile does: from this checkout's
`.lefthook/scripts`, against another repository named by `--repo`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import GateOutcome, Ticket, Workspace
from loregarden.services.gates import gate_runner
from loregarden.services.orchestration_profile import OrchestrationProfile
from ruamel.yaml import YAML
from tests.repo_paths import REPO_ROOT
from tests.toolchain import CLIENT_MODULES, require_client_modules

_SCRIPT = REPO_ROOT / ".lefthook" / "scripts" / "client-oxlint.sh"
_PROFILE = REPO_ROOT / "agent_context" / "orchestration" / "loregarden.yaml"
EX_UNAVAILABLE = 69

#: A rule oxlint fixes safely, raised to an error so the gate fails on it.
_OXLINTRC = '{"rules": {"no-useless-rename": "error"}}'
_LINT_ERROR = "export function f(o: { a: number }) {\n  const { a: a } = o;\n  return a;\n}\n"
_CLEAN = "export function f(o: { a: number }) {\n  const { a } = o;\n  return a;\n}\n"


@pytest.fixture
def client_repo(tmp_path: Path) -> Path:
    """A client shaped like the real one, which keeps oxlint out of node_modules by .gitignore."""
    repo = tmp_path / "repo"
    client = repo / "client"
    (client / "src").mkdir(parents=True)
    (client / "package.json").write_text('{"name": "client"}')
    (client / ".gitignore").write_text("node_modules\n")
    (client / ".oxlintrc.json").write_text(_OXLINTRC)
    (client / "src" / "main.ts").write_text(_CLEAN)
    return repo


def _link_client_modules(repo: Path) -> None:
    """A ticket worktree's shape: node_modules is a link to the parent's."""
    require_client_modules()
    (repo / "client" / "node_modules").symlink_to(CLIENT_MODULES)


#: oxlint chooses its output format from these, so a test that inherits them
#: passes in one place and fails in another.
_FORMAT_SELECTING_ENV = ("GITHUB_ACTIONS", "GITHUB_ACTION", "CI", "CLAUDECODE", "AI_AGENT")


def _gate(
    repo: Path, *flags: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", *_FORMAT_SELECTING_ENV)
        and not k.startswith("CLAUDE_CODE")
    }
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", str(_SCRIPT), "--repo", str(repo), *flags],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def _out(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def test_a_lint_error_fails_the_gate_with_oxlints_location(client_repo: Path) -> None:
    _link_client_modules(client_repo)
    (client_repo / "client" / "src" / "planted.ts").write_text(_LINT_ERROR)

    result = _gate(client_repo)

    assert result.returncode not in (0, EX_UNAVAILABLE), _out(result)
    assert "src/planted.ts:2:" in _out(result), _out(result)
    assert "no-useless-rename" in _out(result), _out(result)


@pytest.mark.parametrize(
    "where",
    [{}, {"GITHUB_ACTIONS": "true", "CI": "true"}, {"CLAUDECODE": "1"}],
    ids=["plain", "github-actions", "agent"],
)
def test_the_gates_output_names_the_location_wherever_it_runs(
    client_repo: Path, where: dict[str, str]
) -> None:
    _link_client_modules(client_repo)
    (client_repo / "client" / "src" / "planted.ts").write_text(_LINT_ERROR)

    result = _gate(client_repo, extra_env=where)

    assert "src/planted.ts:2:" in _out(result), _out(result)


def test_a_clean_client_passes(client_repo: Path) -> None:
    _link_client_modules(client_repo)

    result = _gate(client_repo, "--scope", "worktree")

    assert result.returncode == 0, _out(result)


def test_the_fixer_fixes_what_oxlint_can_and_the_gate_then_passes(client_repo: Path) -> None:
    _link_client_modules(client_repo)
    planted = client_repo / "client" / "src" / "planted.ts"
    planted.write_text(_LINT_ERROR)

    _gate(client_repo, "--fix")

    assert planted.read_text() == _CLEAN
    assert _gate(client_repo).returncode == 0


def test_no_client_toolchain_is_unavailable_not_a_lint_error(client_repo: Path) -> None:
    (client_repo / "client" / "src" / "planted.ts").write_text(_LINT_ERROR)

    result = _gate(client_repo)

    assert result.returncode == EX_UNAVAILABLE, _out(result)
    assert "oxlint could not run" in _out(result), _out(result)


def test_a_repository_with_no_client_has_nothing_to_lint(tmp_path: Path) -> None:
    result = _gate(tmp_path)

    assert result.returncode == 0, _out(result)
    assert "nothing to lint" in _out(result), _out(result)


def _profile() -> OrchestrationProfile:
    return OrchestrationProfile.model_validate(YAML(typ="safe").load(_PROFILE))


def _oxlint_gate(profile: OrchestrationProfile) -> str:
    [command] = [c for c in profile.gates.commands if "oxlint" in c]
    return command


def test_the_profile_lints_and_fixes_through_the_wrapper_never_npx() -> None:
    profile = _profile()
    assert "client-oxlint.sh" in _oxlint_gate(profile)
    assert "{workspace_root}" in _oxlint_gate(profile)
    [fixer] = [c for c in profile.gates.autofix_commands if "oxlint" in c]
    assert "client-oxlint.sh" in fixer and fixer.endswith("--fix"), fixer
    assert not [c for c in [*profile.gates.commands, *profile.gates.autofix_commands] if "npx" in c]


def test_the_profiles_gate_with_no_toolchain_is_unavailable(client_repo: Path) -> None:
    """End to end: the profile's own line, through the runner, is parked, not sent as work."""
    (client_repo / "client" / "src" / "planted.ts").write_text(_LINT_ERROR)
    profile = OrchestrationProfile(slug="client-oxlint")
    profile.gates.enabled = True
    profile.gates.commands = [_oxlint_gate(_profile())]
    workspace = Workspace(slug="client-oxlint", name="oxlint", repo_path=str(client_repo))
    ticket = Ticket(id="ox-1", external_id="OX-1", workspace_id="ws", title="t")
    with mock.patch.object(settings, "repo_root", REPO_ROOT):
        context = gate_runner.build_gate_context(
            workspace=workspace, ticket=ticket, from_stage="a", to_stage="b", repo_root=client_repo
        )
        command = gate_runner.format_gate_command(profile.gates.commands[0], context)
        result = gate_runner._run_command(command, client_repo)

    assert str(_SCRIPT) in command
    assert result.outcome is GateOutcome.UNAVAILABLE, result
