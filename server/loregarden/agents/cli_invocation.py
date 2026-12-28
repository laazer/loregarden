"""What every CLI adapter builds: the invocation, its environment, shared argv helpers.

`CliInvocation` is the value each per-provider builder returns (`cli_claude`,
`cli_cursor`, `cli_codex`, `cli_opencode`, `cli_local_runners`); `invocation_env` is
the environment every one of them is spawned with. Provider choice lives in
`cli_adapters`.
"""

import logging
import os
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.mcp.caller import ORCHESTRATED_ENV, RUN_ID_ENV
from loregarden.services.git.git_subprocess import (
    GH_USER_ENV,
    GhAccountUnavailable,
    configured_gh_token,
    without_git_bindings,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CliInvocation:
    argv: list[str]
    stdin_prompt: str | None = None
    use_prompt_file: bool = False
    #: A file the RENDERED command redirects stdin from (``< path``), for an
    #: adapter that reads its prompt on stdin and has no flag to name a file.
    #: A supervised run never needs it: ``agent_spawn`` writes ``stdin_prompt``
    #: to the run's own prompt file and the wrapper redirects from there. A
    #: terminal handoff has no such writer, so the path travels on the
    #: invocation (see ``render_terminal_handoff_command``).
    stdin_file: str = ""
    interactive: bool = False
    adapter: str = "local"
    cwd: str = ""
    resume_session_id: str = ""
    # Overlaid on the spawning process's environment, not a replacement for it.
    # Only opencode populates this: it has no MCP flag, so its per-run config
    # travels as OPENCODE_CONFIG_CONTENT (see ``mcp_context.mcp_cli_env``).
    env: dict[str, str] = field(default_factory=dict)
    # What this invocation actually pinned, after the workspace/ticket/stage/agent
    # tiers were resolved — recorded on the run so a token count can be turned
    # into a cost. Empty means nothing was pinned and the CLI chose for itself,
    # which is unknown rather than a default anyone here can name; the stream's
    # own report wins over these when it carries one (see ``agents.run_usage``).
    model: str = ""
    effort: str = ""


#: Settings that bind a process to THIS server's state. An agent subprocess
#: inherits the server's environment, and with these in it any ad-hoc
#: ``from loregarden.main import app`` the agent runs resolves the production
#: database — the app lifespan then reaps the very orchestration that spawned
#: it (lg-workflow-integrity-756: an implementer booted the app under
#: ``TestClient`` to exercise an endpoint, and failed its own run). The paths an
#: agent legitimately reaches the control plane through do not need them:
#: ``scripts/loregarden-cli.sh`` resolves the primary checkout from the worktree's
#: git common dir, and the stdio MCP entry (`mcp_context`) sets its own root.
STATE_BINDING_ENV_VARS = (
    "LOREGARDEN_REPO_ROOT",
    "LOREGARDEN_DATABASE_URL",
    "LOREGARDEN_MEMORY_SQLITE_URL",
)

#: The server's own ``uv run`` virtualenv. An agent works in another checkout,
#: often another workspace, and poetry and uv both obey ``VIRTUAL_ENV`` over the
#: project's own environment: a loremaker verify run's ``poetry run pytest`` used
#: loregarden's venv, lacked ``cryptography``, and could not collect a test.
SERVER_VENV_ENV_VARS = ("VIRTUAL_ENV",)

#: A supervised run's identity (see ``mcp.caller``). Stripped from what a
#: subprocess inherits and set only by ``resolve_cli_invocation``, so a chat or
#: terminal session spawned by a process that itself carries one never claims a
#: run it is not.
RUN_IDENTITY_ENV_VARS = (ORCHESTRATED_ENV, RUN_ID_ENV)

#: Overlaid on every headless claude run loregarden spawns. Auto memory loads
#: the operator's personal MEMORY.md index (~6K tokens, re-read every turn) into
#: agents that have loregarden's own memory and learnings tools; it is the
#: operator's, not the ticket's. A human's terminal handoff keeps it.
ISOLATED_CLAUDE_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def invocation_env(invocation: CliInvocation) -> dict[str, str]:
    """Full environment for spawning ``invocation``.

    The supervising process's environment, minus ``STATE_BINDING_ENV_VARS``,
    ``RUN_IDENTITY_ENV_VARS``, ``SERVER_VENV_ENV_VARS`` and git's repo bindings (``without_git_bindings``:
    a ``GIT_DIR`` or ``GIT_CONFIG_PARAMETERS`` the server inherited from the shell
    that started it would otherwise steer every agent's own ``git`` and ``gh``
    calls), plus the invocation's own overlay, which is applied last and so may
    set any of them deliberately. Taken at call time rather than import so a
    variable the supervising process sets after import still reaches the agent.

    ``GH_TOKEN`` is set to the ``LOREGARDEN_GH_USER`` account's token when that
    is configured, so an agent's own ``gh`` calls act as the same account the
    server's do. An unresolvable account is logged and the agent spawned
    anyway: most stages never call ``gh``, the doctor's ``gh_account`` check
    reports the cause, and an agent ``gh`` call that needed it fails visibly.
    """
    stripped = {*STATE_BINDING_ENV_VARS, *RUN_IDENTITY_ENV_VARS, *SERVER_VENV_ENV_VARS}
    env = {k: v for k, v in without_git_bindings(os.environ).items() if k not in stripped}
    try:
        gh_token = configured_gh_token()
    except GhAccountUnavailable as exc:
        logger.warning("agent spawned without the %s account's gh token: %s", GH_USER_ENV, exc)
        gh_token = None
    if gh_token:
        env["GH_TOKEN"] = gh_token
    env.update(invocation.env)
    return env


def cli_bin(name: str, env_key: str) -> str:
    override = os.environ.get(env_key)
    if override:
        return override
    found = shutil.which(name)
    return found or name


def append_model_flag(argv: list[str], model: str) -> None:
    if model:
        argv.extend(["--model", model])


def append_claude_effort_flag(argv: list[str], effort: str) -> None:
    """`claude --effort <low|medium|high|xhigh|max>`. Claude-only — cursor folds
    effort into the model id instead (see ``apply_cursor_effort``)."""
    if effort:
        argv.extend(["--effort", effort])


def env_command_override(
    *,
    agent_id: str,
    prompt: str,
    prompt_file: Path,
    skill_name: str,
    workspace_root: Path,
) -> CliInvocation | None:
    """Honor a per-agent ``LOREGARDEN_AGENT_<ID>_CMD`` argv template, if set."""
    override = os.environ.get(f"LOREGARDEN_AGENT_{agent_id.upper()}_CMD")
    if not override:
        return None
    argv = shlex.split(
        override.format(
            prompt_file=str(prompt_file),
            prompt=prompt,
            agent_id=agent_id,
            skill=skill_name,
            workspace=str(workspace_root),
        )
    )
    return CliInvocation(argv=argv, stdin_prompt=None, cwd=str(workspace_root))
