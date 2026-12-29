"""A one-shot turn that acts may not end while a command it started still runs."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import uuid
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import background_work_stop_hook as hook
from loregarden.agents import stage_report_stop_hook
from loregarden.agents.cli_adapters import build_triage_invocation
from loregarden.agents.cli_hook_settings import chat_hook_settings
from loregarden.models.domain import CliAdapter, Workspace
from loregarden.services import cli_agent_runner
from loregarden.services.integration_merge_agent import INTEGRATION_MERGE_CLI_PROFILE


def _stdin(status: str) -> str:
    task = {"id": "b1", "type": "shell", "status": status, "command": "pytest tests/x.py"}
    return json.dumps({"session_id": uuid.uuid4().hex, "background_tasks": [task]})


@pytest.fixture(autouse=True)
def state_dir(tmp_path: Path):
    with mock.patch.object(stage_report_stop_hook, "_STATE_DIR", tmp_path / "state"):
        yield


def test_a_stop_is_refused_while_a_task_runs_and_names_it():
    answer = json.loads(hook.main(_stdin("running")))
    assert answer["decision"] == "block"
    assert "pytest tests/x.py" in answer["reason"]


def test_a_stop_goes_through_once_nothing_runs():
    assert hook.main(_stdin("completed")) == ""
    assert hook.main(json.dumps({"session_id": "s"})) == ""


def test_a_task_that_never_ends_cannot_hold_the_turn_forever():
    stdin = _stdin("running")
    answers = [hook.main(stdin) for _ in range(stage_report_stop_hook.MAX_BLOCKS + 1)]
    assert all(answers[:-1])
    assert answers[-1] == ""


def test_unreadable_input_lets_the_turn_end_and_says_so(capsys):
    assert hook.main("not json") == ""
    assert "unreadable hook input" in capsys.readouterr().err


def _stop_command(settings: str) -> str:
    return json.loads(settings)["hooks"]["Stop"][0]["hooks"][0]["command"]


def test_the_installed_command_runs_and_refuses(tmp_path: Path):
    """The command as the CLI spawns it: another directory, this server's interpreter."""
    ran = subprocess.run(
        shlex.split(_stop_command(chat_hook_settings(hold_for_background=True))),
        input=_stdin("running"),
        cwd=tmp_path,
        env={**os.environ, "TMPDIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)["decision"] == "block"


@pytest.mark.parametrize("hold", [True, False])
def test_only_a_turn_that_asks_for_it_is_held(tmp_path: Path, hold: bool):
    """A chat turn answers a person, and may leave work running."""
    argv = build_triage_invocation(
        agent_id="repair",
        adapter=CliAdapter.CLAUDE,
        prompt="p",
        prompt_file=tmp_path / "p.md",
        skill_name="",
        workspace_root=tmp_path,
        hold_for_background=hold,
    ).argv
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert ("Stop" in settings["hooks"]) is hold


def test_a_merge_turn_is_launched_held(isolated_db, tmp_path: Path):
    """From the merge turn's own profile through to what the CLI is asked for."""
    with (
        mock.patch.object(
            cli_agent_runner, "build_triage_invocation", side_effect=RuntimeError("stop here")
        ) as build,
        pytest.raises(RuntimeError, match="stop here"),
    ):
        cli_agent_runner.run_cli_agent_turn(
            INTEGRATION_MERGE_CLI_PROFILE,
            workspace=Workspace(slug="w", name="w", repo_path=str(tmp_path)),
            prompt="p",
            workspace_root=tmp_path,
            adapter=CliAdapter.CLAUDE,
        )
    assert build.call_args.kwargs["hold_for_background"] is True
