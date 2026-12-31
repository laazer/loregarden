"""The ``--settings`` JSON and shell guards every CLI run is handed.

Lifted out of `cli_adapters` when that module passed its 1500-line cap, which
is where the merge of `loregarden/lg-milestone-that-1428` into
`integration/lg-milestone-that-491` put it: both sides grew it. One subject —
what a run's hooks are and which adapter has none — and a leaf, depending on
nothing else in the adapter layer, so `cli_adapters` re-exports these names and
every caller keeps its import.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import sys
from pathlib import Path

from loregarden.agents.control_plane_http_hook import GUARDED_API_ENV
from loregarden.agents.mcp_context import unverified_api_base_url
from loregarden.config import settings
from loregarden.models.domain import CliAdapter
from loregarden.services.path_resolve import resolve_sqlite_path

logger = logging.getLogger(__name__)


def permission_bypass_enabled() -> bool:
    raw = os.environ.get("LOREGARDEN_ALLOW_PERMISSION_BYPASS")
    if raw is None:
        return False
    return raw.lower() in {"1", "true", "yes"}


# Claude Code's own `--permission-mode` vocabulary, set by the operator through
# `LOREGARDEN_CLAUDE_PERMISSION_MODE` or `settings`. We do not own the set, and a
# closed enum here would refuse a mode the CLI adds before we noticed.
def claude_permission_mode() -> str:  # py-org: allow-string - the CLI's vocabulary, not ours
    if permission_bypass_enabled():
        return os.environ.get("LOREGARDEN_CLAUDE_PERMISSION_MODE", "bypassPermissions")
    return os.environ.get("LOREGARDEN_CLAUDE_PERMISSION_MODE", settings.claude_permission_mode)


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
    copy. The hook opens it read-only (``agents/stage_report_criteria``). The repo
    root is named for the same reason: this server's files (captured screenshots, the
    gate profile) resolve against it. ``-P`` keeps the agent's current directory off
    the import path: from a loregarden ticket's ``server/`` the hook would otherwise
    run that branch's half-edited code.
    """
    db_path = resolve_sqlite_path(settings.database_url, settings.repo_root)
    command = (
        f"env LOREGARDEN_REPO_ROOT={shlex.quote(str(settings.repo_root))} "
        f"{shlex.quote(sys.executable)} -P -m loregarden.agents.stage_report_stop_hook "
        f"--db {shlex.quote(str(db_path))}"
    )
    return {
        "hooks": [
            {"type": "command", "command": command, "timeout": STAGE_REPORT_HOOK_TIMEOUT_SECONDS}
        ]
    }


_STASH_GUARD = Path(__file__).with_name("shared_stash_guard.py")
_SUITE_GUARD = Path(__file__).with_name("unleased_suite_guard.py")
_HOOK_BYPASS_GUARD = Path(__file__).with_name("hook_bypass_guard.py")
_BROAD_KILL_GUARD = Path(__file__).with_name("broad_kill_guard.py")
_RULE_COMMAND_GUARD = Path(__file__).with_name("rule_command_guard.py")
_HTTP_GUARD = Path(__file__).with_name("control_plane_http_hook.py")


def _control_plane_http_hook() -> dict[str, object]:
    command = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_HTTP_GUARD))} "
        f"{shlex.quote(unverified_api_base_url())}"
    )
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}


def cursor_http_guard_env() -> dict[str, str]:
    """The environment that turns on the cursor plugin's HTTP guard for one run.

    The plugin's ``hooks.json`` is one static file for every cursor run, chat
    included, so the address the hook refuses travels beside it.
    """
    return {GUARDED_API_ENV: unverified_api_base_url()}


#: The cursor plugin whose ``beforeShellExecution`` hooks run the shell guards.
#: cursor-agent takes no settings flag; ``--plugin-dir`` is the one way to hand
#: it a hook per run, without writing into the workspace or the home directory.
#: A `git` shim on PATH does not reach it: cursor runs commands in `zsh -ilc`,
#: and macOS's /etc/zprofile puts the real git back in front.
CURSOR_GUARD_PLUGIN = Path(__file__).with_name("cursor_plugin")

#: Why no hook keeps each adapter's shell off the shared stash stack, or "" when
#: one does or the adapter has no shell. The same hooks carry every shell guard
#: (`_shell_guard_hooks`), so an adapter named here also runs `git commit
#: --no-verify` / `LEFTHOOK=0`, unleased parallel suites and a broad `pkill` unrefused:
#: its prompt is the only thing between it and them. `test_shared_stash_guard`
#: fails when a new adapter declares neither.
STASH_GUARD_UNSUPPORTED: dict[CliAdapter, str] = {
    CliAdapter.CLAUDE: "",
    CliAdapter.CURSOR: "",
    CliAdapter.LMSTUDIO: "",  # its tools are this server's MCP tools; it has no shell
    CliAdapter.LOCAL: "",  # runs no model and no commands
    CliAdapter.CODEX: "codex exec is given no pre-command hook",
    CliAdapter.OPENCODE: "opencode run is given no pre-command hook",
}


def warn_if_stash_unguarded(adapter: str) -> None:
    reason = STASH_GUARD_UNSUPPORTED[CliAdapter(adapter)]
    if reason:
        logger.warning(
            "%s; `git stash` is forbidden to this %s agent by its prompt only", reason, adapter
        )


def _shell_guard_hooks() -> list[dict[str, object]]:
    commands = [
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_STASH_GUARD))} --agent-run",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_SUITE_GUARD))}",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_HOOK_BYPASS_GUARD))}",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_BROAD_KILL_GUARD))}",
        # Reads the operator's own checks from the run's environment; none, no answer.
        f"{shlex.quote(sys.executable)} {shlex.quote(str(_RULE_COMMAND_GUARD))}",
    ]
    return [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 10}]}
        for command in commands
    ]


def chat_hook_settings(*, judged_on_work: bool = False) -> str:
    """``--settings`` JSON for a one-shot or chat turn: the shell guards.

    ``judged_on_work`` adds what a turn nobody watches needs: the hook that keeps its
    Bash off this control plane's HTTP API (``agents/control_plane_http_hook``),
    and the ``Stop`` hook that keeps it from ending while a command it started
    still runs (``agents/background_work_stop_hook``).
    """
    hooks: dict[str, list[dict[str, object]]] = {"PreToolUse": _shell_guard_hooks()}
    if judged_on_work:
        hooks["PreToolUse"].insert(0, _control_plane_http_hook())
        command = f"{shlex.quote(sys.executable)} -m loregarden.agents.background_work_stop_hook"
        hooks["Stop"] = [{"hooks": [{"type": "command", "command": command, "timeout": 60}]}]
    return json.dumps({"hooks": hooks})


def stage_run_hook_settings(*, stage_report: bool) -> str:
    """``--settings`` JSON for a run this control plane supervises.

    Every supervised run gets the ``PreToolUse`` hooks that keep its Bash off
    this control plane's HTTP API (``agents/control_plane_http_hook``), off the
    shared stash stack (``agents/shared_stash_guard``), from running a
    parallel suite without a lease (``agents/unleased_suite_guard``), from
    skipping git hooks (``agents/hook_bypass_guard``), and from killing other
    sessions' pushes (``agents/broad_kill_guard``); a stage run also gets the
    stage-report ``Stop`` hook.
    """
    hooks: dict[str, list[dict[str, object]]] = {
        "PreToolUse": [_control_plane_http_hook(), *_shell_guard_hooks()]
    }
    if stage_report:
        hooks["Stop"] = [_stage_report_stop_hook()]
    return json.dumps({"hooks": hooks})
