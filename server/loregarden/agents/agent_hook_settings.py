"""The ``--settings`` hooks a headless claude run is spawned with.

Pure builders: each returns the JSON (or hook entry) for one hook family — the
stage-report ``Stop`` hook, the control-plane HTTP guard, and the shell guards
every supervised run and chat turn carries. ``cli_adapters`` decides which
invocation gets which.
"""

import json
import shlex
import sys
from pathlib import Path

from loregarden.agents.mcp_context import unverified_api_base_url
from loregarden.config import settings
from loregarden.services.path_resolve import resolve_sqlite_path

#: Long enough for the reject check to run the reviewer's tests from a cold
#: `uv run` (`stage_report_reject`). Claude Code's default is 60s, and a hook
#: past its timeout lets the stop through, so a slow test is checked at
#: completion instead, never trapping the turn.
STAGE_REPORT_HOOK_TIMEOUT_SECONDS = 600


def stage_report_hook_settings() -> str:
    """``--settings`` JSON installing the stage-report ``Stop`` hook.

    A stage run is one headless turn; this refuses the turn's end until the stage
    report is out (see ``agents/stage_report_stop_hook``). Run by this server's own
    interpreter, so the hook parses reports with the same code completion does.
    """
    return json.dumps({"hooks": {"Stop": [_stage_report_stop_hook()]}})


def _stage_report_stop_hook() -> dict[str, object]:
    """The ``Stop`` hook, naming this server's own database for its criteria check.

    Named here rather than inherited: the agent's environment carries no database
    binding (``STATE_BINDING_ENV_VARS``), and a sandbox server must name its own
    copy. The hook opens it read-only (``agents/stage_report_criteria``).
    """
    db_path = resolve_sqlite_path(settings.database_url, settings.repo_root)
    command = (
        f"{shlex.quote(sys.executable)} -m loregarden.agents.stage_report_stop_hook "
        f"--db {shlex.quote(str(db_path))}"
    )
    return {
        "hooks": [
            {"type": "command", "command": command, "timeout": STAGE_REPORT_HOOK_TIMEOUT_SECONDS}
        ]
    }


def _control_plane_http_hook() -> dict[str, object]:
    command = (
        f"{shlex.quote(sys.executable)} -m loregarden.agents.control_plane_http_hook "
        f"{shlex.quote(unverified_api_base_url())}"
    )
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}


_STASH_GUARD = Path(__file__).with_name("shared_stash_guard.py")
_SUITE_GUARD = Path(__file__).with_name("unleased_suite_guard.py")
_HOOK_BYPASS_GUARD = Path(__file__).with_name("hook_bypass_guard.py")


def _shell_guard_hooks() -> list[dict[str, object]]:
    commands = [
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_STASH_GUARD))} --agent-run",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_SUITE_GUARD))}",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_HOOK_BYPASS_GUARD))}",
    ]
    return [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}
        for command in commands
    ]


def chat_hook_settings() -> str:
    """``--settings`` JSON for a chat turn: the shell guards and nothing else."""
    return json.dumps({"hooks": {"PreToolUse": _shell_guard_hooks()}})


def stage_run_hook_settings(*, stage_report: bool) -> str:
    """``--settings`` JSON for a run this control plane supervises.

    Every supervised run gets the ``PreToolUse`` hooks that keep its Bash off
    this control plane's HTTP API (``agents/control_plane_http_hook``), off the
    shared stash stack (``agents/shared_stash_guard``), from running a
    parallel suite without a lease (``agents/unleased_suite_guard``), and from
    skipping git hooks (``agents/hook_bypass_guard``); a stage run
    also gets the stage-report ``Stop`` hook.
    """
    hooks: dict[str, list[dict[str, object]]] = {
        "PreToolUse": [_control_plane_http_hook(), *_shell_guard_hooks()]
    }
    if stage_report:
        hooks["Stop"] = [_stage_report_stop_hook()]
    return json.dumps({"hooks": hooks})
