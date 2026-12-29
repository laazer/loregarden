"""A pipeline agent's Bash cannot reach this control plane's HTTP API.

lg-milestone-that-1315 was filed by a review lane that, refused
`loregarden_create_ticket`, curled `POST /api/tickets` instead. The hook denies
the command text naming this server's address; other ports stay open.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from loregarden.agents import control_plane_http_hook
from loregarden.agents.cli_claude import build_interactive_invocation
from loregarden.agents.cli_hook_settings import stage_run_hook_settings
from loregarden.agents.control_plane_http_hook import GUARDED_API_ENV, denial

BASE = "http://127.0.0.1:8000"


@pytest.mark.parametrize(
    "command",
    [
        "curl -s -X POST http://127.0.0.1:8000/api/tickets -d @body.json",
        "curl localhost:8000/mcp",
        "wget -qO- 'http://0.0.0.0:8000/api/tickets'",
        "python -c \"import httpx; httpx.post('http://[::1]:8000/api/tickets')\"",
        "http POST LOCALHOST:8000/api/tickets title=x",
    ],
)
def test_a_command_naming_the_control_plane_is_denied(command):
    assert denial(command, BASE)


@pytest.mark.parametrize(
    "command",
    [
        # A sandbox instance or the agent's own dev server, on another port.
        "curl http://127.0.0.1:8001/api/tickets",
        "curl http://localhost:80001/",
        "uv run pytest tests/test_api.py -q",
        "grep -rn '127.0.0.1' server/",
    ],
)
def test_other_addresses_and_commands_are_left_alone(command):
    assert not denial(command, BASE)


def test_a_configured_host_is_matched_as_well_as_loopback():
    base = "http://devbox.local:9100"
    assert denial("curl devbox.local:9100/api/tickets", base)
    assert denial("curl 127.0.0.1:9100/api/tickets", base)


def _hook_command(settings_json: str) -> str:
    settings = json.loads(settings_json)
    (command,) = [
        hook["command"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry["matcher"] == "Bash"
        for hook in entry["hooks"]
        if "control_plane_http_hook" in hook["command"]
    ]
    return command


def test_every_supervised_run_installs_the_hook_and_stage_runs_keep_their_stop_hook():
    assert "Stop" not in json.loads(stage_run_hook_settings(stage_report=False))["hooks"]
    assert "Stop" in json.loads(stage_run_hook_settings(stage_report=True))["hooks"]
    _hook_command(stage_run_hook_settings(stage_report=False))


def test_a_chat_turn_gets_no_http_hook(tmp_path):
    """Chat surfaces are not orchestrated and may use the API as a person would."""
    prompt = tmp_path / "prompt.md"
    prompt.write_text("hi", encoding="utf-8")
    invocation = build_interactive_invocation(
        adapter="claude", prompt_file=prompt, workspace_root=tmp_path, orchestrated=False
    )
    assert not any("control_plane_http_hook" in arg for arg in invocation.argv)


def test_the_installed_command_denies_as_claude_code_runs_it():
    command = _hook_command(stage_run_hook_settings(stage_report=False))
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "curl -X POST 127.0.0.1:8000/api/tickets"},
    }
    done = subprocess.run(
        shlex.split(command),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    decision = json.loads(done.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "mcp__loregarden" in decision["permissionDecisionReason"]


def test_an_unreadable_input_does_not_wedge_bash():
    command = _hook_command(stage_run_hook_settings(stage_report=False))
    done = subprocess.run(
        shlex.split(command), input="not json", capture_output=True, text=True, timeout=60
    )
    # Exit 1 is Claude Code's non-blocking hook error: reported, and the tool runs.
    assert done.returncode == 1
    assert done.stdout == ""


def _system_pythons() -> list[str]:
    system = "/usr/bin/python3"
    return [sys.executable, *([system] if Path(system).exists() else [])]


@pytest.mark.parametrize("python", _system_pythons())
def test_cursor_is_refused_only_on_a_run_that_names_the_address(python):
    """cursor-agent's hook file is static, so the address arrives in the run's environment."""
    env = {key: value for key, value in os.environ.items() if key != GUARDED_API_ENV}

    def answer(**extra: str) -> str:
        return subprocess.run(
            [python, control_plane_http_hook.__file__, "--cursor"],
            input=json.dumps({"command": "curl 127.0.0.1:8000/api/tickets"}),
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout

    assert json.loads(answer(**{GUARDED_API_ENV: BASE}))["permission"] == "deny"
    assert answer() == ""
