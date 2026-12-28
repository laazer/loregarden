"""No agent's `pkill` can reach another session's push.

On 2026-12-24 two sessions cleaned up a stuck push of their own with a pattern
that named only the shared scripts, and each killed a blobert push it had never
heard of. One of those had passed its whole suite.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import broad_kill_guard
from loregarden.agents.broad_kill_guard import denial
from loregarden.agents.cli_hook_settings import chat_hook_settings, stage_run_hook_settings
from loregarden.agents.executors.tool_auto_approve import (
    denied_cli_tool_message,
    is_chat_auto_approved_cli_tool,
)
from tests.repo_paths import REPO_ROOT
from tests.test_hook_bypass_guard import _answer
from tests.test_unleased_suite_guard import _cursor_chat, _cursor_stage

#: What the two sessions sent, but for what followed on the line.
LEFTHOOK_INCIDENT = (
    'kill 1392 2>/dev/null; sleep 1; pkill -f "lefthook.*pre-push" 2>/dev/null; LOG=/tmp/push3.log'
)
CAPACITY_INCIDENT = (
    'kill 3252 2>/dev/null; pkill -f "server-tests.sh" 2>/dev/null; '
    'pkill -f "capacity-run.sh" 2>/dev/null; sleep 1; ps aux'
)

REFUSED = [
    LEFTHOOK_INCIDENT,
    CAPACITY_INCIDENT,
    'pkill -f "capacity-run.sh"',
    'pkill -f "lefthook.*pre-push"',
    "pkill -f lefthook",
    "pkill lefthook",
    "pkill -x lefthook",
    "killall lefthook",
    "killall -9 git",
    "killall -m 'left.*'",
    "pkill -f 'git push'",
    "pkill -f pre-push",
    "pkill -f 'capacity run'",
    "pkill -f 'capacity-run.sh pre-push server-tests'",
    "pkill -f 'capacity run.*pre-push'",
    "pkill -f pytest",
    "pkill -f 'python -m pytest'",
    "pkill -f '\\-m pytest'",
    "pkill -f jest",
    "pkill -f run_tests.gd",
    "pkill -f godot-tests.sh",
    "pkill -9 -f capacity-run.sh",
    "pkill -TERM -f capacity-run.sh",
    "pkill --signal KILL --full capacity-run.sh",
    "pkill -if CAPACITY-RUN",
    "pkill -u $USER -f capacity-run.sh",
    "pkill -f -- capacity-run.sh",
    "pkill -f '[c]apacity-run'",
    'pkill -f "$MINE|capacity-run.sh"',
    "pkill -f my-own-script.sh lefthook",  # macOS takes several patterns
    "pkill -v -f my-own-script.sh",  # everything else
    "pkill -f .",
    "sudo pkill -f capacity-run.sh",
    "timeout 5 /usr/bin/pkill -f capacity-run.sh",
    "sh -c 'pkill -f capacity-run.sh'",
    "x=$(pkill -f capacity-run.sh)",
    "bash <<'EOF'\npkill -f capacity-run.sh\nEOF",
    # The same reach, spelled with pgrep.
    "kill $(pgrep -f capacity-run.sh)",
    "kill -9 `pgrep -f lefthook`",
    "pgrep -f capacity-run.sh | xargs kill",
    "pgrep -f capacity-run.sh | xargs -n1 kill -9",
]

ALLOWED = [
    "kill 3252",
    "kill -TERM 62944 78244",
    "kill $PUSH_PID",
    "pkill -P 78244",
    "pkill -TERM -P $(cat $S/task.pid)",
    "pkill -P 78244 -f capacity-run.sh",
    "pkill --parent 78244 -f lefthook",
    "pkill -F push.pid",
    "pkill -g 4411 lefthook",
    # Narrowed to what is the session's own.
    "pkill -f '/w/.claude/worktrees/mine/.*capacity-run.sh'",
    "pkill -f 'worktrees/mine/server/.venv/bin/python -m pytest'",
    "pkill -f 'git push -u origin fix/mine'",
    "pkill -f 'capacity-run.sh.*lg-mine-829: ruff check'",
    'pkill -f "$S/capacity-run.sh"',
    'pkill -f "${W}/.venv/bin/python.*pytest"',
    # Nothing to do with a push.
    "pkill -f 'task server'",
    "pkill -f 'uvicorn loregarden.main:app'",
    "pkill -f 'Google Chrome for Testing'",
    "pkill -f 'vite --port 5183'",
    "pkill -f cloud-sql-proxy",
    "pkill -f 'next dev'",
    "killall octave",
    "killall lefthook-viewer",  # killall takes whole names
    # Harmless: a look, or no signal at all.
    "pgrep -fl capacity-run.sh",
    "pgrep -f capacity-run.sh",
    "pgrep -fl lefthook; kill $(cat mine.pid)",
    "pkill -0 -f capacity-run.sh",
    # Another machine's processes.
    "ssh box pkill -f pytest",
    "docker exec api pkill -f pytest",
    # Only mentions one.
    "git commit -m 'never pkill -f capacity-run.sh'",
    "echo pkill -f capacity-run.sh",
    "grep -rn pkill lefthook.yml",
    "man pkill",
    "cat <<'EOF' > notes.txt\npkill -f capacity-run.sh\nEOF",
    "pkill -f 'unclosed(group'",  # pkill refuses it too
    "pkill",
    "ls",
]


@pytest.mark.parametrize("command", REFUSED)
def test_it_refuses_a_kill_that_reaches_another_sessions_push(command):
    assert "reaches other sessions" in denial(command)


@pytest.mark.parametrize("command", ALLOWED)
def test_it_allows_a_kill_that_does_not(command):
    assert denial(command) == ""


def test_the_refusal_names_the_pattern_and_what_to_run_instead():
    reason = denial(CAPACITY_INCIDENT)
    assert "`pkill -f server-tests.sh`" in reason
    assert "`kill <pid>`" in reason
    assert "`pkill -P <pid>`" in reason


def test_unreadably_nested_text_is_refused():
    assert denial("$(" * 2000 + "pkill -f x")


# --- the permission bridge and the chat policy agree with it ---------------------------


@pytest.mark.parametrize("command", REFUSED)
def test_the_bridge_denies_and_chat_never_approves_it(command):
    assert "reaches other sessions" in denied_cli_tool_message("Bash", {"command": command})
    assert is_chat_auto_approved_cli_tool("Bash", {"command": command}) is False


# --- where it is installed ----------------------------------------------------------


def _installed(settings_json: str) -> list[str]:
    return [
        hook["command"]
        for entry in json.loads(settings_json)["hooks"]["PreToolUse"]
        if entry["matcher"] == "Bash"
        for hook in entry["hooks"]
        if "broad_kill_guard" in hook["command"]
    ]


def _system_pythons() -> list[str]:
    """What a hook's `python3` may be: this interpreter, and macOS's own 3.9 where it exists."""
    system = "/usr/bin/python3"
    return [sys.executable, *([system] if Path(system).exists() else [])]


@pytest.mark.parametrize("python", _system_pythons())
def test_it_runs_as_a_script_under_the_hooks_python(python):
    script = str(Path(broad_kill_guard.__file__))
    denied = _answer([python, script], {"tool_input": {"command": LEFTHOOK_INCIDENT}})
    assert json.loads(denied)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _answer([python, script], {"tool_input": {"command": "kill 3252"}}) == ""


@pytest.mark.parametrize(
    "settings_json",
    [
        stage_run_hook_settings(stage_report=True),
        stage_run_hook_settings(stage_report=False),
        chat_hook_settings(),
    ],
)
def test_the_command_claude_is_given_denies(settings_json):
    (command,) = _installed(settings_json)
    payload = {"tool_input": {"command": CAPACITY_INCIDENT}}
    assert '"deny"' in _answer(shlex.split(command), payload)


@pytest.mark.parametrize("build", [_cursor_stage, _cursor_chat])
def test_every_cursor_agent_loads_a_plugin_whose_hook_denies(build, tmp_path):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("hi", encoding="utf-8")
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "cursor"}):
        argv = build(prompt, tmp_path)
    plugin = argv[argv.index("--plugin-dir") + 1]
    config = json.loads((Path(plugin) / "hooks" / "hooks.json").read_text())
    (hook,) = [
        hook
        for hook in config["hooks"]["beforeShellExecution"]
        if "broad_kill_guard" in hook["command"]
    ]
    command = hook["command"].replace("${CURSOR_PLUGIN_ROOT}", plugin)
    verdict = json.loads(_answer(["sh", "-c", command], {"command": CAPACITY_INCIDENT}))
    assert verdict["permission"] == "deny"


def test_this_repository_runs_it():
    (command,) = _installed((REPO_ROOT / ".claude" / "settings.json").read_text())
    shipped = REPO_ROOT / ".claude" / "hooks" / "broad_kill_guard.py"
    assert shipped.resolve() == Path(broad_kill_guard.__file__).resolve()
    verdict = _answer(
        ["sh", "-c", command],
        {"tool_input": {"command": LEFTHOOK_INCIDENT}},
        CLAUDE_PROJECT_DIR=str(REPO_ROOT),
    )
    assert '"deny"' in verdict


def test_the_plugin_runs_it_in_a_repository_without_its_own_copy(tmp_path):
    (command,) = _installed((REPO_ROOT / "claude-plugin" / "hooks" / "hooks.json").read_text())
    assert command.endswith('plugin_dispatch.py" broad_kill_guard')
    dispatch = REPO_ROOT / ".claude" / "hooks" / "plugin_dispatch.py"
    verdict = _answer(
        [shutil.which("python3") or sys.executable, str(dispatch), "broad_kill_guard"],
        {"tool_input": {"command": LEFTHOOK_INCIDENT}, "cwd": str(tmp_path)},
        CLAUDE_PROJECT_DIR=str(tmp_path),
    )
    assert '"deny"' in verdict
