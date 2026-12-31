"""A pass from an agent that writes code is held open until the checks on its work pass.

Real commands on a real worktree with a real pre-commit hook: what is refused, what is
left to the gate, and that a non-coding agent runs nothing.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import finish_checks_context, stage_report_checks
from loregarden.agents import stage_report_stop_hook as hook
from loregarden.agents.cli_hook_settings import stage_report_hook_settings
from loregarden.config import settings
from loregarden.mcp.caller import RUN_ID_ENV
from loregarden.models.domain import RunStatus
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from sqlmodel import Session
from tests.test_run_worktree_commit import _cut_tree, _dirty, _ticket, _workspace
from tests.test_stage_report_criteria import PASS
from tests.worktree_helpers import git, make_repo

LINT = "sh -c 'echo service.py:1: bad name; exit 1'"
TYPES = "sh -c 'echo service.py:9: bad type; exit 1'"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / "service.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a tracked source file")
    return repo


@pytest.fixture(autouse=True)
def state_dir(tmp_path: Path):
    with mock.patch.object(hook, "_STATE_DIR", tmp_path / "state"):
        yield


@pytest.fixture(name="stop")
def stop_fixture(session, repo, monkeypatch):
    """End an implement turn with a pass, over the given gate commands and hook."""

    def stop(
        commands: list[str], *, hook_script: str = "", agent_id: str = "backend_implementer"
    ) -> tuple[str | None, Path]:
        workspace = _workspace(session, repo)
        ticket = _ticket(session, workspace, commit=True)
        root, run = _cut_tree(session, workspace, ticket, status=RunStatus.RUNNING)
        run.agent_id = agent_id
        session.add(run)
        session.commit()
        _dirty(root)
        if hook_script:
            hooks = repo / ".git" / "hooks"
            hooks.mkdir(exist_ok=True)
            (hooks / "pre-commit").write_text(f"#!/bin/sh\n{hook_script}\n")
            (hooks / "pre-commit").chmod(0o755)
        profile = OrchestrationProfile(
            slug="p", name="p", gates=GatesConfig(enabled=True, commands=commands)
        )
        monkeypatch.setattr(
            finish_checks_context, "resolve_orchestration_profile", lambda _: profile
        )
        stop_input = hook.StopHookInput(session_id="s", last_assistant_message=PASS)
        with mock.patch.dict(os.environ, {RUN_ID_ENV: run.id}):
            database = Path(session.get_bind().url.database)
            return hook.decide(stop_input, [], db_path=database), root

    return stop


def test_every_failing_check_is_named_in_one_refusal(stop):
    reason, _ = stop([LINT, "true", TYPES], hook_script="echo too complex; exit 1")

    assert reason is not None
    assert "3 of the checks" in reason
    assert "service.py:1: bad name" in reason
    assert "service.py:9: bad type" in reason
    assert "too complex" in reason
    assert "write your stage report again" in reason


def test_the_commit_hook_reads_the_uncommitted_work_and_nothing_is_committed(stop):
    reason, root = stop([], hook_script="git diff --cached --name-only; exit 1")

    assert reason is not None and "service.py" in reason
    assert git(root, "log", "-1", "--format=%s").stdout.strip() == "a tracked source file"


def test_checks_that_pass_end_the_turn(stop):
    assert stop(["true"], hook_script="exit 0")[0] is None


def test_an_agent_that_writes_no_code_is_not_held_on_the_checks(stop):
    assert stop([LINT], hook_script="exit 1", agent_id="verifier")[0] is None


def test_a_failure_in_other_works_files_is_left_to_the_gate(stop, capsys):
    reason, _ = stop(["sh -c 'echo elsewhere/other.py:3: bad; exit 1'"])

    assert reason is None
    assert "not this ticket's" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["no-such-program-here", "sh -c 'exit 69'"])
def test_a_check_that_could_not_run_is_left_to_the_gate(stop, capsys, command):
    assert stop([command])[0] is None
    assert "no verdict" in capsys.readouterr().err


def test_checks_past_the_time_budget_are_left_to_the_gate(stop, monkeypatch, capsys):
    monkeypatch.setattr(stage_report_checks, "BUDGET_SECONDS", 0)

    assert stop([LINT])[0] is None
    assert "out of time" in capsys.readouterr().err


def test_the_budget_leaves_time_to_answer_before_claude_code_gives_up():
    assert (
        stage_report_checks.BUDGET_SECONDS < stage_report_checks.STAGE_REPORT_HOOK_TIMEOUT_SECONDS
    )


def test_a_check_reads_the_tickets_tree_not_the_servers(stop):
    reason, root = stop(["sh -c 'echo root=$LOREGARDEN_REPO_ROOT; exit 1'"])

    assert reason is not None and f"root={root}" in reason


def test_the_hook_command_runs_the_servers_code_from_inside_a_loregarden_worktree(tmp_path):
    """The agent's directory may hold a `loregarden` package of its own, mid-edit."""
    package = tmp_path / "loregarden"
    package.mkdir()
    (package / "__init__.py").write_text("raise RuntimeError('the ticket branch was loaded')\n")
    command = json.loads(stage_report_hook_settings())["hooks"]["Stop"][0]["hooks"][0]["command"]

    result = subprocess.run(
        shlex.split(command),
        input=json.dumps({"session_id": "s", "last_assistant_message": "no report yet"}),
        capture_output=True,
        text=True,
        cwd=tmp_path,
        # Its refusal count is kept in the temp directory, and outlives a test run.
        env={**os.environ, "TMPDIR": str(tmp_path)},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == "block"
    assert f"LOREGARDEN_REPO_ROOT={settings.repo_root}" in command
