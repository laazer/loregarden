"""Every runtime guard on every launch path is enforced or has a written reason not to be.

Each path is built by its real builder, and each guard is judged by running the
hooks that invocation installs, in the environment it would run in.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import uuid
from collections.abc import Callable
from itertools import product
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_adapters import (
    build_triage_invocation,
    resolve_cli_invocation,
    resolve_terminal_handoff_invocation,
)
from loregarden.agents.cli_claude import build_interactive_invocation, claude_stage_ask_invocation
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.control_plane_http_hook import GUARDED_API_ENV
from loregarden.agents.guard_coverage import SHELL_GUARDS, LaunchPath, RuntimeGuard, guard_gap
from loregarden.agents.mcp_context import unverified_api_base_url
from loregarden.agents.rule_command_guard import RULE_CHECKS_ENV
from loregarden.models.domain import CliAdapter, Workspace
from loregarden.services import cli_agent_runner
from loregarden.services.cli_agent_runner import CliAgentProfile
from loregarden.services.integration_merge_agent import INTEGRATION_MERGE_CLI_PROFILE
from loregarden.services.triage_service import TRIAGE_CLI_PROFILE
from tests.test_broad_kill_guard import CAPACITY_INCIDENT
from tests.test_hook_bypass_guard import INCIDENT as HOOK_BYPASS_INCIDENT
from tests.test_shared_stash_guard import INCIDENT as STASH_INCIDENT
from tests.test_unleased_suite_guard import INCIDENT as SUITE_INCIDENT

ADAPTERS = [adapter for adapter in CliAdapter if adapter is not CliAdapter.DEFAULT]

#: The adapters a path exists for; the rest it refuses to launch.
PATH_ADAPTERS = {
    LaunchPath.STAGE: ADAPTERS,
    LaunchPath.CHAT: ADAPTERS,
    LaunchPath.MERGE_TURN: ADAPTERS,
    LaunchPath.STAGE_ASK: [CliAdapter.CLAUDE],
    LaunchPath.HANDOFF: [
        CliAdapter.CLAUDE,
        CliAdapter.CURSOR,
        CliAdapter.CODEX,
        CliAdapter.OPENCODE,
    ],
}

#: What each shell guard exists to refuse.
REFUSED_COMMANDS = {
    RuntimeGuard.SHARED_STASH: STASH_INCIDENT,
    RuntimeGuard.UNLEASED_SUITE: SUITE_INCIDENT,
    RuntimeGuard.HOOK_BYPASS: HOOK_BYPASS_INCIDENT,
    RuntimeGuard.BROAD_KILL: CAPACITY_INCIDENT,
    RuntimeGuard.OPERATOR_COMMANDS: "npm publish",
    RuntimeGuard.CONTROL_PLANE_HTTP: f"curl {unverified_api_base_url()}/api/tickets",
}

#: The hook programs behind each guard. A stage run's report hook also holds the
#: turn for background work, so it answers for both.
GUARD_PROGRAMS = {
    RuntimeGuard.SHARED_STASH: ("shared_stash_guard",),
    RuntimeGuard.UNLEASED_SUITE: ("unleased_suite_guard",),
    RuntimeGuard.HOOK_BYPASS: ("hook_bypass_guard",),
    RuntimeGuard.BROAD_KILL: ("broad_kill_guard",),
    RuntimeGuard.CONTROL_PLANE_HTTP: ("control_plane_http_hook",),
    RuntimeGuard.OPERATOR_COMMANDS: ("rule_command_guard",),
    RuntimeGuard.BACKGROUND_WORK: ("background_work_stop_hook", "stage_report_stop_hook"),
    RuntimeGuard.STAGE_REPORT: ("stage_report_stop_hook",),
}

#: What every launch this control plane runs itself is given when an operator has
#: such a check on (`command_check_env`); a pasted handoff command is not.
OPERATOR_CHECKS = {
    RULE_CHECKS_ENV: json.dumps(
        {
            "repo": "/nowhere",
            "checks": [
                {"rule": "Never publish", "patterns": ["npm publish"], "on_break": "refuse"}
            ],
        }
    )
}

RUNNING_TASK = {"id": "b1", "type": "shell", "status": "running", "command": "pytest tests/x.py"}


class _Built(Exception):
    """Carries the invocation out of a turn that must not start a process."""


def _stage(tmp_path: Path, adapter: CliAdapter) -> list[CliInvocation]:
    built = []
    for bypass in ("0", "1"):  # claude is bridged without bypass, print mode with it
        with mock.patch.dict(os.environ, {"LOREGARDEN_ALLOW_PERMISSION_BYPASS": bypass}):
            built.append(
                resolve_cli_invocation(
                    agent_id="qa",
                    prompt="p",
                    prompt_file=tmp_path / "prompt.md",
                    skill_name="",
                    workspace_root=tmp_path,
                    run_id="r",
                )
            )
    return built


def _turn(profile: CliAgentProfile, tmp_path: Path, adapter: CliAdapter) -> CliInvocation:
    """What a one-shot turn on ``profile`` would launch, from its own runner."""

    def build(**kwargs):
        raise _Built(build_triage_invocation(**kwargs))

    with (
        mock.patch.object(cli_agent_runner, "build_triage_invocation", side_effect=build),
        pytest.raises(_Built) as raised,
    ):
        cli_agent_runner.run_cli_agent_turn(
            profile,
            workspace=Workspace(slug="w", name="w", repo_path=str(tmp_path)),
            prompt="p",
            workspace_root=tmp_path,
            adapter=adapter,
        )
    return raised.value.args[0]


def _chat(tmp_path: Path, adapter: CliAdapter) -> list[CliInvocation]:
    built = [_turn(TRIAGE_CLI_PROFILE, tmp_path, adapter)]
    if adapter is CliAdapter.CLAUDE:
        built.append(
            build_interactive_invocation(
                adapter=adapter,
                prompt_file=tmp_path / "prompt.md",
                workspace_root=tmp_path,
                orchestrated=False,
            )
        )
    return built


def _merge_turn(tmp_path: Path, adapter: CliAdapter) -> list[CliInvocation]:
    return [_turn(INTEGRATION_MERGE_CLI_PROFILE, tmp_path, adapter)]


def _stage_ask(tmp_path: Path, adapter: CliAdapter) -> list[CliInvocation]:
    return [
        claude_stage_ask_invocation(
            session_id="s",
            prompt="p",
            cwd=tmp_path,
            system_prompt_file=None,
            model="m",
            max_budget_usd="1",
        )
    ]


def _handoff(tmp_path: Path, adapter: CliAdapter) -> list[CliInvocation]:
    return [
        resolve_terminal_handoff_invocation(
            agent_id="qa",
            prompt="p",
            prompt_file=tmp_path / "prompt.md",
            skill_name="",
            workspace_root=tmp_path,
        )
    ]


BUILDERS: dict[LaunchPath, Callable[[Path, CliAdapter], list[CliInvocation]]] = {
    LaunchPath.STAGE: _stage,
    LaunchPath.CHAT: _chat,
    LaunchPath.MERGE_TURN: _merge_turn,
    LaunchPath.STAGE_ASK: _stage_ask,
    LaunchPath.HANDOFF: _handoff,
}


def _launches(path: LaunchPath, adapter: CliAdapter, tmp_path: Path) -> list[CliInvocation]:
    (tmp_path / "prompt.md").write_text("hi", encoding="utf-8")
    # The suite forces the `local` adapter; stage and handoff resolve it from here.
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": adapter.value}):
        return BUILDERS[path](tmp_path, adapter)


def _claude_hooks(invocation: CliInvocation, event: str) -> list[str]:
    argv = invocation.argv
    if "--settings" not in argv:
        return []
    hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]
    return [
        hook["command"]
        for entry in hooks.get(event, [])
        if entry.get("matcher", "Bash") == "Bash"
        for hook in entry["hooks"]
    ]


def _cursor_hooks(invocation: CliInvocation) -> list[str]:
    argv = invocation.argv
    if "--plugin-dir" not in argv:
        return []
    plugin = argv[argv.index("--plugin-dir") + 1]
    config = json.loads((Path(plugin) / "hooks" / "hooks.json").read_text())
    return [
        hook["command"].replace("${CURSOR_PLUGIN_ROOT}", plugin)
        for hook in config["hooks"]["beforeShellExecution"]
    ]


def _hooks(guard: RuntimeGuard, invocation: CliInvocation) -> list[str]:
    """The installed hook commands that carry ``guard``."""
    if guard in SHELL_GUARDS:
        installed = _claude_hooks(invocation, "PreToolUse") + _cursor_hooks(invocation)
    else:
        installed = _claude_hooks(invocation, "Stop")
    return [hook for hook in installed if any(name in hook for name in GUARD_PROGRAMS[guard])]


def _answer(hook: str, payload: dict, invocation: CliInvocation, cwd: Path) -> str:
    env = {key: value for key, value in os.environ.items() if key != GUARDED_API_ENV}
    done = subprocess.run(
        ["sh", "-c", hook],
        input=json.dumps(payload),
        env={**env, **invocation.env, "TMPDIR": str(cwd)},
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _enforces(guard: RuntimeGuard, invocation: CliInvocation, cwd: Path) -> bool:
    hooks = _hooks(guard, invocation)
    if guard in SHELL_GUARDS:
        command = REFUSED_COMMANDS[guard]
        payload = {"command": command, "tool_input": {"command": command}, "cwd": str(cwd)}
        return any('"deny"' in _answer(hook, payload, invocation, cwd) for hook in hooks)
    payload = {"session_id": uuid.uuid4().hex, "last_assistant_message": "done"}
    if guard is RuntimeGuard.BACKGROUND_WORK:
        payload["background_tasks"] = [RUNNING_TASK]
        return any(
            RUNNING_TASK["command"] in _answer(hook, payload, invocation, cwd) for hook in hooks
        )
    return any('"block"' in _answer(hook, payload, invocation, cwd) for hook in hooks)


CELLS = [
    (guard, path, adapter)
    for path, guard in product(LaunchPath, RuntimeGuard)
    for adapter in PATH_ADAPTERS[path]
]


@pytest.mark.parametrize(("guard", "path", "adapter"), CELLS)
def test_a_guard_holds_on_a_path_or_says_why_not(guard, path, adapter, isolated_db, tmp_path):
    gap = guard_gap(guard, path, adapter)
    for invocation in _launches(path, adapter, tmp_path):
        if path is not LaunchPath.HANDOFF:
            invocation.env.update(OPERATOR_CHECKS)
        enforced = _enforces(guard, invocation, tmp_path)
        assert enforced is not bool(gap), (
            f"{guard.value} on a {adapter.value} {path.value} launch: "
            + (f"enforced, but declared missing ({gap})" if enforced else "not enforced, no reason")
        )


def test_every_installed_hook_belongs_to_a_declared_guard(isolated_db, tmp_path):
    """A new hook must join `RuntimeGuard`, or nothing asks where else it belongs."""
    assert set(GUARD_PROGRAMS) == set(RuntimeGuard)
    known = [name for names in GUARD_PROGRAMS.values() for name in names]
    for path, adapters in PATH_ADAPTERS.items():
        for adapter in adapters:
            for invocation in _launches(path, adapter, tmp_path):
                installed = [
                    *_claude_hooks(invocation, "PreToolUse"),
                    *_claude_hooks(invocation, "Stop"),
                    *_cursor_hooks(invocation),
                ]
                assert [hook for hook in installed if not any(n in hook for n in known)] == []


def test_a_profile_must_say_whether_its_turn_is_judged_on_its_work():
    fields = {
        field.name: getattr(TRIAGE_CLI_PROFILE, field.name)
        for field in dataclasses.fields(CliAgentProfile)
        if field.name != "judged_on_work"
    }
    with pytest.raises(TypeError, match="judged_on_work"):
        CliAgentProfile(**fields)
