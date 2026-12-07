"""No agent this control plane spawns, and no session in this repo, can skip the git hooks.

On 2026-12-04 the triage chat agent committed in a blobert worktree with
`LEFTHOOK=0 git commit`. The bridge's policy knew only `--no-verify`/`-n`, and a
chat turn runs under `bypassPermissions`, so nothing refused it.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import hook_bypass_guard
from loregarden.agents.agent_hook_settings import chat_hook_settings, stage_run_hook_settings
from loregarden.agents.executors.tool_auto_approve import (
    denied_cli_tool_message,
    is_chat_auto_approved_cli_tool,
)
from loregarden.agents.hook_bypass_guard import denial
from tests.repo_paths import REPO_ROOT
from tests.test_unleased_suite_guard import _cursor_chat, _cursor_stage

#: What the triage agent sent, but for the paths.
INCIDENT = "cd /w/blobert && git add -A && LEFTHOOK=0 git commit -m 'fix: spawn order'"

REFUSED = [
    INCIDENT,
    "LEFTHOOK=0 git commit -m x",
    "LEFTHOOK=false git commit -m x",
    "LEFTHOOK= git commit -m x",
    "LEFTHOOK=$OFF git commit -m x",
    "LEFTHOOK_EXCLUDE=ruff git commit -m x",
    "FOO=1 LEFTHOOK=0 git push",
    "env LEFTHOOK=0 git commit -m x",
    "env -u GIT_DIR LEFTHOOK=0 git commit -m x",
    "timeout 60 env LEFTHOOK_EXCLUDE=server-tests git push",
    "export LEFTHOOK=0; git commit -m x",
    "export LEFTHOOK=0",
    "export FOO=1 LEFTHOOK_EXCLUDE=ruff",
    "declare -x LEFTHOOK=0",
    "LEFTHOOK=0",
    "sh -c 'LEFTHOOK=0 git commit -m x'",
    'bash -lc "env LEFTHOOK=0 git push"',
    "eval 'LEFTHOOK=0 git commit -m x'",
    "git commit --no-verify -m x",
    "git commit --no-verif -m x",
    "git -C repo commit -n -m x",
    "git commit -anm x",
    "git commit -na",
    "/usr/bin/git commit -n -m x",
    "npm test && git commit -n -m x",
    "git push --no-verify origin HEAD",
    "git merge --no-verify feature",
    "git am --no-verify 0001.patch",
    "git rebase --no-verify main",
    "git -c core.hooksPath=/dev/null commit -m x",
    "git -c core.hookspath=/tmp/empty push",
    "echo 'git commit --no-verify",  # an unclosed quote: fail closed on what it names
]

ALLOWED = [
    "git commit -m x",
    "git commit -am 'fix n things'",
    "git commit -mnothing",
    "git commit -m -n",
    "git commit -m '-n is forbidden'",
    "git commit -F msg.txt",
    "git commit -m 'never LEFTHOOK=0 or --no-verify'",
    "git commit -m x -- -n",
    "git push -n origin HEAD",  # dry run
    "git merge -n feature",  # no diffstat
    "git log --no-verify",
    "grep LEFTHOOK lefthook.yml",
    "grep -rn 'LEFTHOOK=0' .",
    "rg LEFTHOOK_EXCLUDE=ruff docs",
    "echo LEFTHOOK=0",
    "printf '%s\\n' 'LEFTHOOK=0 git commit'",
    "LEFTHOOK=1 git commit -m x",
    "LEFTHOOK=true git commit -m x",
    "LEFTHOOK_CONFIG=lefthook.yml git commit -m x",
    "env FOO=1 git commit -m x",
    "git -c user.name=x commit -m y",
    "cat <<'EOF' > notes.txt\nLEFTHOOK=0 git commit --no-verify\nEOF",
    "ls",
]


@pytest.mark.parametrize("command", REFUSED)
def test_it_refuses_a_hook_bypass(command):
    assert "skips this repository's git hooks" in denial(command)


@pytest.mark.parametrize("command", ALLOWED)
def test_it_allows_what_only_mentions_one(command):
    assert denial(command) == ""


def test_it_names_the_form_it_refused():
    assert "`LEFTHOOK=0`" in denial(INCIDENT)
    assert "`git push --no-verify`" in denial("git push --no-verify")


def test_unreadably_nested_text_is_refused():
    assert denial("$(" * 2000 + "git commit")


# --- the permission bridge and the chat policy agree with it ---------------------------


@pytest.mark.parametrize("command", REFUSED)
def test_the_bridge_denies_and_chat_never_approves_it(command):
    assert "skips this repository's git hooks" in denied_cli_tool_message(
        "Bash", {"command": command}
    )
    assert is_chat_auto_approved_cli_tool("Bash", {"command": command}) is False


# --- where it is installed ----------------------------------------------------------


def _answer(argv: list[str], payload: dict, **env: str) -> str:
    done = subprocess.run(
        argv,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={**os.environ, **env},
    )
    return done.stdout


def _installed(settings_json: str) -> list[str]:
    return [
        hook["command"]
        for entry in json.loads(settings_json)["hooks"]["PreToolUse"]
        if entry["matcher"] == "Bash"
        for hook in entry["hooks"]
        if "hook_bypass_guard" in hook["command"]
    ]


def _system_pythons() -> list[str]:
    """What a hook's `python3` may be: this interpreter, and macOS's own 3.9 where it exists."""
    system = "/usr/bin/python3"
    return [sys.executable, *([system] if Path(system).exists() else [])]


@pytest.mark.parametrize("python", _system_pythons())
def test_it_runs_as_a_script_under_the_hooks_python(python):
    script = str(Path(hook_bypass_guard.__file__))
    denied = _answer([python, script], {"tool_input": {"command": INCIDENT}})
    assert json.loads(denied)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _answer([python, script], {"tool_input": {"command": "git commit -m x"}}) == ""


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
    assert '"deny"' in _answer(shlex.split(command), {"tool_input": {"command": INCIDENT}})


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
        if "hook_bypass_guard" in hook["command"]
    ]
    command = hook["command"].replace("${CURSOR_PLUGIN_ROOT}", plugin)
    verdict = json.loads(_answer(["sh", "-c", command], {"command": INCIDENT}))
    assert verdict["permission"] == "deny"
    assert verdict["agent_message"] == verdict["user_message"]


def test_this_repository_runs_it(tmp_path):
    project = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
    (command,) = _installed(json.dumps(project))
    shipped = REPO_ROOT / ".claude" / "hooks" / "hook_bypass_guard.py"
    assert shipped.resolve() == Path(hook_bypass_guard.__file__).resolve()
    verdict = _answer(
        ["sh", "-c", command],
        {"tool_input": {"command": INCIDENT}},
        CLAUDE_PROJECT_DIR=str(REPO_ROOT),
    )
    assert '"deny"' in verdict


def test_the_plugin_runs_it_in_a_repository_without_its_own_copy(tmp_path):
    plugin = json.loads((REPO_ROOT / "claude-plugin" / "hooks" / "hooks.json").read_text())
    (command,) = _installed(json.dumps(plugin))
    assert command.endswith('plugin_dispatch.py" hook_bypass_guard')
    dispatch = REPO_ROOT / ".claude" / "hooks" / "plugin_dispatch.py"
    done = _answer(
        [shutil.which("python3") or sys.executable, str(dispatch), "hook_bypass_guard"],
        {"tool_input": {"command": INCIDENT}, "cwd": str(tmp_path)},
        CLAUDE_PROJECT_DIR=str(tmp_path),
    )
    assert '"deny"' in done
