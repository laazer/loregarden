import json
import logging
import os
import shlex
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from loregarden.agents.cli_tool_ids import STAGE_ASK_CLI_TOOLS
from loregarden.agents.mcp_context import (
    append_mcp_cli_args,
    chat_turn_env,
    mcp_cli_env,
    resolve_api_base_url,
    resolve_mcp_url,
    supervised_run_env,
    unverified_api_base_url,
)
from loregarden.agents.tool_grants import claude_tool_flags
from loregarden.config import settings
from loregarden.mcp.caller import ORCHESTRATED_ENV, RUN_ID_ENV
from loregarden.models.domain import ChatSurface, CliAdapter
from loregarden.models.domain.enums import CliTool
from loregarden.models.domain.schemas import StudioAgentToolGrants
from loregarden.services.cli_settings import (
    adapter_model_pins_apply,
    apply_cursor_effort,
    resolve_effective_adapter,
    resolve_effort_for_adapter,
    resolve_lmstudio_base_url,
    resolve_lmstudio_max_iterations,
    resolve_model_for_adapter,
    ticket_effort_for_adapter,
    ticket_model_for_adapter,
)
from loregarden.services.git_subprocess import (
    GH_USER_ENV,
    GhAccountUnavailable,
    GitDirsUnresolved,
    configured_gh_token,
    linked_worktree_git_dirs,
)
from loregarden.services.path_resolve import resolve_sqlite_path

logger = logging.getLogger(__name__)

DEFAULT_CLAUDE_USER_PROMPT = (
    "Execute the Loregarden stage task described in the appended system prompt. "
    "Work in the workspace directory and complete the stage deliverables."
)

DEFAULT_CURSOR_USER_PROMPT = (
    "Execute the Loregarden stage task below. Work in the workspace and complete "
    "the stage deliverables.\n\n"
)

DEFAULT_TRIAGE_USER_PROMPT = (
    "Reply to the operator based on the ticket context in the system prompt. "
    "Be concise and actionable."
)


DEFAULT_BRANCH_TRIAGE_USER_PROMPT = (
    "Execute the operator's request in the workspace repository. "
    "Run git and shell commands when needed, then report what you did and relevant output."
)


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

#: A supervised run's identity (see ``mcp.caller``). Stripped from what a
#: subprocess inherits and set only by ``resolve_cli_invocation``, so a chat or
#: terminal session spawned by a process that itself carries one never claims a
#: run it is not.
RUN_IDENTITY_ENV_VARS = (ORCHESTRATED_ENV, RUN_ID_ENV)


def invocation_env(invocation: CliInvocation) -> dict[str, str]:
    """Full environment for spawning ``invocation``.

    The supervising process's environment, minus ``STATE_BINDING_ENV_VARS`` and
    ``RUN_IDENTITY_ENV_VARS``, plus the invocation's own overlay. Taken at call
    time rather than import so a variable the supervising process sets after
    import still reaches the agent.

    ``GH_TOKEN`` is set to the ``LOREGARDEN_GH_USER`` account's token when that
    is configured, so an agent's own ``gh`` calls act as the same account the
    server's do. An unresolvable account is logged and the agent spawned
    anyway: most stages never call ``gh``, the doctor's ``gh_account`` check
    reports the cause, and an agent ``gh`` call that needed it fails visibly.
    """
    stripped = {*STATE_BINDING_ENV_VARS, *RUN_IDENTITY_ENV_VARS}
    env = {k: v for k, v in os.environ.items() if k not in stripped}
    try:
        gh_token = configured_gh_token()
    except GhAccountUnavailable as exc:
        logger.warning("agent spawned without the %s account's gh token: %s", GH_USER_ENV, exc)
        gh_token = None
    if gh_token:
        env["GH_TOKEN"] = gh_token
    env.update(invocation.env)
    return env


def _bin(name: str, env_key: str) -> str:
    override = os.environ.get(env_key)
    if override:
        return override
    found = shutil.which(name)
    return found or name


def permission_bypass_enabled() -> bool:
    raw = os.environ.get("LOREGARDEN_ALLOW_PERMISSION_BYPASS")
    if raw is None:
        return False
    return raw.lower() in {"1", "true", "yes"}


def _claude_permission_mode() -> str:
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

#: The cursor plugin whose ``beforeShellExecution`` hooks run the shell guards.
#: cursor-agent takes no settings flag; ``--plugin-dir`` is the one way to hand
#: it a hook per run, without writing into the workspace or the home directory.
#: A `git` shim on PATH does not reach it: cursor runs commands in `zsh -ilc`,
#: and macOS's /etc/zprofile puts the real git back in front.
_CURSOR_GUARD_PLUGIN = Path(__file__).with_name("cursor_plugin")

#: Why no hook keeps each adapter's shell off the shared stash stack, or "" when
#: one does or the adapter has no shell. The same hooks carry every shell guard
#: (`_shell_guard_hooks`), so an adapter named here also runs `git commit
#: --no-verify` / `LEFTHOOK=0` and unleased parallel suites unrefused: its prompt
#: is the only thing between it and them. `test_shared_stash_guard` fails when a
#: new adapter declares neither.
STASH_GUARD_UNSUPPORTED: dict[CliAdapter, str] = {
    CliAdapter.CLAUDE: "",
    CliAdapter.CURSOR: "",
    CliAdapter.LMSTUDIO: "",  # its tools are this server's MCP tools; it has no shell
    CliAdapter.LOCAL: "",  # runs no model and no commands
    CliAdapter.CODEX: "codex exec is given no pre-command hook",
    CliAdapter.OPENCODE: "opencode run is given no pre-command hook",
}


def _warn_if_stash_unguarded(adapter: str) -> None:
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


def _append_model_flag(argv: list[str], model: str) -> None:
    if model:
        argv.extend(["--model", model])


def _append_claude_effort_flag(argv: list[str], effort: str) -> None:
    """`claude --effort <low|medium|high|xhigh|max>`. Claude-only — cursor folds
    effort into the model id instead (see ``apply_cursor_effort``)."""
    if effort:
        argv.extend(["--effort", effort])


def _env_command_override(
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


def _codex_git_dir_flags(workspace_root: Path) -> list[str]:
    """``--add-dir`` flags making a linked worktree's git dirs writable to Codex.

    Codex's workspace-write sandbox allows writes under ``--cd`` only, and a
    linked worktree's index and objects live outside it, so without these every
    ``git add`` / ``git commit`` exits 128 on ``index.lock``. A main checkout
    needs nothing: its ``.git`` is already under the root.
    """
    try:
        dirs = linked_worktree_git_dirs(workspace_root)
    except GitDirsUnresolved as exc:
        logger.warning(
            "codex: could not resolve the git dirs of %s, so its sandbox will not cover "
            "them and git writes from this run will fail: %s",
            workspace_root,
            exc,
        )
        return []
    return [flag for git_dir in dirs for flag in ("--add-dir", str(git_dir))]


def _codex_invocation(
    *,
    prompt: str,
    workspace_root: Path,
    codex_model: str = "",
    orchestrated: bool = False,
    run_id: str = "",
    grant_git_dirs: bool = True,
    chat_run_id: str = "",
) -> CliInvocation:
    # ``--json`` is the Codex equivalent of Claude/Cursor stream-json: events
    # land on stdout as the turn progresses. Without it, exec is silent until
    # the final message, and print-mode's idle timeout treats that silence as a
    # hung process (see CliAgentExecutor._run_print_mode).
    argv = [
        _bin("codex", "LOREGARDEN_CODEX_BIN"),
        "exec",
        "--json",
        "--cd",
        str(workspace_root),
    ]
    if grant_git_dirs:
        argv.extend(_codex_git_dir_flags(workspace_root))
    _append_model_flag(argv, codex_model)
    append_mcp_cli_args(
        argv,
        adapter="codex",
        orchestrated=orchestrated,
        run_id=run_id,
        chat_run_id=chat_run_id,
    )
    argv.append("-")
    return CliInvocation(
        argv=argv,
        # The agent's own shell names the turn too, for `loregarden mcp call`.
        env={} if orchestrated else chat_turn_env(chat_run_id),
        stdin_prompt=prompt,
        adapter="codex",
        cwd=str(workspace_root),
    )


def build_interactive_invocation(
    *,
    adapter: str,
    prompt_file: Path,
    workspace_root: Path,
    resume_session_id: str = "",
    claude_model: str = "",
    claude_effort: str = "",
    partial_messages: bool = False,
    db_session=None,
    orchestrated: bool = True,
    run_id: str = "",
    chat_run_id: str = "",
    tool_grants: StudioAgentToolGrants | None = None,
    mcp_tools: Sequence[str] = (),
    mcp_enabled: bool = True,
    surface: ChatSurface = ChatSurface.HOME,
    agent_slug: str = "",
    extra_dirs: Sequence[Path | str] = (),
    require_stage_report: bool = False,
) -> CliInvocation:
    """A headless `claude` session with permission prompts routed through Loregarden.

    Claude-only, and that is a property of the tools rather than a gap here: the
    bridge holds stdin open and speaks stream-json into the session, which needs
    `--input-format stream-json`. `cursor-agent` has no such flag (see
    `services.run_steering`), so it cannot be driven this way at all — cursor
    stage runs go through `_cursor_print_invocation` regardless of permission
    bypass.

    `partial_messages` adds the token-level events a chat surface needs to show
    reasoning as it forms; without it a thinking block only arrives once it is
    finished, which for a long thought is one jump from nothing to everything.
    Off by default: a stage run writes its stream to a log nobody watches
    keystroke by keystroke, and the extra events are pure volume there.

    ``orchestrated`` defaults True for stage runs. Chat surfaces (triage / Home /
    branch) must pass False so create_ticket and other interactive MCP tools are
    not denied at the MCP dispatch layer.

    ``extra_dirs`` are granted read access beside the workspace root — the
    files a chat turn attached, for instance.

    ``require_stage_report`` installs the stage-report ``Stop`` hook; stage runs
    pass it, chat turns (which report nothing) do not. Every turn gets the
    shared-stash guard.
    """
    cwd = str(workspace_root)

    if adapter == CliAdapter.CLAUDE:
        argv = [
            _bin("claude", "LOREGARDEN_CLAUDE_BIN"),
            "--output-format",
            "stream-json",
            "--input-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            _claude_permission_mode(),
            "--permission-prompt-tool",
            "stdio",
            "--add-dir",
            cwd,
            "--append-system-prompt-file",
            str(prompt_file),
        ]
        if partial_messages:
            argv.append("--include-partial-messages")
        _append_model_flag(argv, claude_model)
        _append_claude_effort_flag(argv, claude_effort)
        for extra in extra_dirs:
            argv.extend(["--add-dir", str(extra)])
        if resume_session_id:
            argv.extend(["--resume", resume_session_id])
        hook_settings = (
            stage_run_hook_settings(stage_report=require_stage_report)
            if orchestrated or require_stage_report
            else chat_hook_settings()
        )
        argv.extend(["--settings", hook_settings])
        argv.extend(
            claude_tool_flags(
                tool_grants,
                mcp_tools=list(mcp_tools),
                mcp_enabled=mcp_enabled,
                surface=surface,
                agent_slug=agent_slug,
            )
        )
        append_mcp_cli_args(
            argv,
            adapter="claude",
            session=db_session,
            orchestrated=orchestrated,
            run_id=run_id,
            granted_servers=(list(tool_grants.mcp_servers) or None) if tool_grants else None,
            chat_run_id="" if orchestrated else chat_run_id,
        )
        return CliInvocation(
            argv=argv,
            env={} if orchestrated else chat_turn_env(chat_run_id),
            interactive=True,
            adapter="claude",
            cwd=cwd,
            resume_session_id=resume_session_id,
            use_prompt_file=True,
        )

    raise ValueError(f"Interactive invocation unsupported for adapter: {adapter}")


def _claude_terminal_handoff_invocation(
    *,
    prompt_file: Path,
    workspace_root: Path,
    claude_model: str = "",
    claude_effort: str = "",
) -> CliInvocation:
    """A normal interactive `claude` session, seeded with the stage's system prompt.

    Unlike `build_interactive_invocation`, this does not use `--permission-prompt-tool
    stdio` — that protocol expects the Loregarden app's own PermissionBridgeRunner on the
    other end of stdin/stdout. Here a human owns the terminal directly, so Claude Code's
    normal interactive permission prompting applies.
    """
    cwd = str(workspace_root)
    argv = [
        _bin("claude", "LOREGARDEN_CLAUDE_BIN"),
        "--add-dir",
        cwd,
        "--append-system-prompt-file",
        str(prompt_file),
        # A trailing positional prompt is submitted as the session's first message even in
        # interactive mode — without it, claude opens an empty REPL and waits for the human
        # to type something instead of starting on the stage immediately. This must come
        # before --model/--mcp-config below: claude's arg parser mis-resolves --mcp-config's
        # value to whichever bare positional comes *last* in argv, so a positional dropped in
        # after --mcp-config gets mistaken for its value (matches _claude_print_invocation's
        # ordering, which places its prompt positional before the flag block for this reason).
        os.environ.get("LOREGARDEN_CLAUDE_USER_PROMPT", DEFAULT_CLAUDE_USER_PROMPT),
    ]
    _append_model_flag(argv, claude_model)
    _append_claude_effort_flag(argv, claude_effort)
    append_mcp_cli_args(argv, adapter="claude")
    return CliInvocation(
        argv=argv,
        interactive=True,
        adapter="claude",
        cwd=cwd,
        use_prompt_file=True,
    )


def resolve_terminal_handoff_invocation(
    *,
    agent_id: str,
    prompt: str,
    prompt_file: Path,
    skill_name: str,
    workspace_root: Path,
    workspace=None,
) -> CliInvocation:
    """Resolve a CLI invocation meant to be copied and run in a human's own terminal.

    Deliberately ignores the app's print-mode/permission-bridge branching in
    `resolve_cli_invocation` — those assume the Loregarden process supervises the
    subprocess. A terminal handoff has no such supervisor, so claude gets a plain
    interactive session and cursor gets its self-contained print-mode invocation
    (cursor has no interactive mode attested in this codebase to build against).
    """
    override = _env_command_override(
        agent_id=agent_id,
        prompt=prompt,
        prompt_file=prompt_file,
        skill_name=skill_name,
        workspace_root=workspace_root,
    )
    if override is not None:
        return override

    selected = resolve_effective_adapter(workspace=workspace, agent_id=agent_id)
    model = resolve_model_for_adapter(selected, workspace)
    effort = resolve_effort_for_adapter(selected, workspace)

    if selected == CliAdapter.CLAUDE:
        return _claude_terminal_handoff_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            claude_model=model,
            claude_effort=effort,
        )

    if selected == CliAdapter.CURSOR:
        return _cursor_print_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            cursor_model=apply_cursor_effort(model, effort),
            prompt_file=prompt_file,
        )

    if selected == CliAdapter.CODEX:
        return _codex_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            codex_model=model,
        )

    if selected == CliAdapter.OPENCODE:
        return _opencode_invocation(
            prompt=prompt,
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            opencode_model=model,
            opencode_effort=effort,
        )

    raise ValueError(
        "Terminal handoff only supports claude/cursor/codex/opencode CLIs "
        f"(workspace resolves to '{selected}')"
    )


def _claude_oauth_env_prefix() -> str:
    """`CLAUDE_CODE_OAUTH_TOKEN=... ` prefix when a cached `claude setup-token` token exists.

    dev-server.sh / config.py prime this same token into the backend's own process env so
    every subprocess *this server* spawns picks it up — see `4fe6525` ("Fix misleading 'not
    logged in' Claude auth errors"). A terminal-handoff command runs in the human's own shell,
    a separate process tree the backend never touches, so it needs the same token applied
    explicitly. Without it, whichever `claude` binary happens to resolve first on the user's
    PATH must already be logged in on its own — which may be a different install/session than
    the one they normally use (e.g. a standalone CLI binary vs. a desktop-app-managed one).
    Reads the token file at paste-time (`$(cat ...)`) rather than inlining the token value
    itself, so a copied command never carries the raw secret and always uses the current token.
    """
    from loregarden.services.usage_service import claude_oauth_token_file_path

    token_path = claude_oauth_token_file_path()
    if not token_path.is_file():
        return ""
    return f'CLAUDE_CODE_OAUTH_TOKEN="$(cat {shlex.quote(str(token_path))})" '


def render_terminal_handoff_command(
    invocation: CliInvocation, *, cleanup_path: Path | None = None, run_id: str | None = None
) -> str:
    """Render an invocation as a short, paste-ready shell command.

    The system prompt is written to disk ahead of time (see
    CliAgentExecutor.prepare_terminal_handoff) and referenced by path, rather than inlined
    via heredoc — a full stage prompt can run tens of KB, and pasting that much text
    directly into a terminal can overwhelm some terminals' paste handling.

    With ``run_id``, the command is bracketed by liveness pings: a check-in that
    records the pasting shell's pid before the CLI starts (``&&`` — a rejected
    check-in means the run was already reaped, so the CLI must not start against
    it), and an exit ping after the CLI ends so the run row is settled even when
    the session finishes without completing the stage. Without these, a handoff
    AgentRun stays RUNNING forever — blocking triage chat and the self-improve
    restart watcher — since no process supervises it.
    """
    prefix = _claude_oauth_env_prefix() if invocation.adapter == CliAdapter.CLAUDE else ""
    # An invocation whose MCP config rides in the environment (opencode) would
    # otherwise reach the operator's shell configured for nothing at all, and the
    # agent would run the stage with no loregarden_* tools rather than fail loudly.
    prefix += "".join(
        f"{key}={shlex.quote(value)} " for key, value in sorted(invocation.env.items())
    )
    command = prefix + " ".join(shlex.quote(token) for token in invocation.argv)
    # Attached to the CLI itself, before the cleanup and the exit ping that
    # follow it under `;` — a redirect appended after those would feed the
    # prompt to `rm` and leave the agent waiting on a terminal's stdin.
    if invocation.stdin_file:
        command += f" < {shlex.quote(invocation.stdin_file)}"
    if run_id is not None:
        base = f"{resolve_api_base_url()}/api/runs/{run_id}"
        checkin = (
            f"curl -fsS -X POST -H 'Content-Type: application/json' "
            f'--data "{{\\"pid\\": $$}}" {shlex.quote(base + "/handoff-checkin")} > /dev/null'
        )
        command = f"{checkin} && {command}"
    if cleanup_path is not None:
        command += f" ; rm -rf {shlex.quote(str(cleanup_path))}"
    if run_id is not None:
        exited = f"curl -fsS -X POST {shlex.quote(base + '/handoff-exited')} > /dev/null 2>&1"
        command += f" ; {exited}"
    return command


def _claude_print_invocation(
    *,
    prompt_file: Path,
    workspace_root: Path,
    claude_model: str = "",
    claude_effort: str = "",
    run_id: str = "",
) -> CliInvocation:
    output_format = os.environ.get("LOREGARDEN_CLAUDE_OUTPUT_FORMAT", settings.claude_output_format)
    argv = [
        _bin("claude", "LOREGARDEN_CLAUDE_BIN"),
        "-p",
        "--output-format",
        output_format,
        "--permission-mode",
        _claude_permission_mode(),
        "--add-dir",
        str(workspace_root),
        "--append-system-prompt-file",
        str(prompt_file),
        os.environ.get("LOREGARDEN_CLAUDE_USER_PROMPT", DEFAULT_CLAUDE_USER_PROMPT),
    ]
    if output_format == "stream-json":
        # `-p --output-format stream-json` requires verbose mode, and partial
        # messages provide the stdout heartbeat print mode relies on.
        argv[2:2] = ["--verbose", "--include-partial-messages"]
    _append_model_flag(argv, claude_model)
    _append_claude_effort_flag(argv, claude_effort)
    argv.extend(["--settings", stage_run_hook_settings(stage_report=True)])
    append_mcp_cli_args(argv, adapter="claude", orchestrated=True, run_id=run_id)
    return CliInvocation(argv=argv, use_prompt_file=True, adapter="claude", cwd=str(workspace_root))


def _cursor_print_invocation(
    *,
    prompt: str,
    workspace_root: Path,
    cursor_model: str = "",
    orchestrated: bool = False,
    prompt_file: Path | None = None,
) -> CliInvocation:
    """Shared by every cursor stage run (`orchestrated=True`) and a human terminal
    handoff (`orchestrated=False`, the default) — see `resolve_cli_invocation` vs
    `resolve_terminal_handoff_invocation`.

    Print mode is cursor's only usable stage mode: it cannot be bridged (no
    `--input-format`), so `--trust --force` is the one permission lever, and with
    bypass off the CLI applies its own defaults instead.

    Default ``stream-json`` (+ ``--stream-partial-output``) feeds the live run log
    as the agent thinks and tools fire; ``text`` only prints when the run ends.

    **The prompt travels on stdin, never in argv.** `cursor-agent` takes a
    positional prompt and has no flag naming a file, and a stage prompt runs tens
    of KB — which is argv-length territory. It is worse than that on the live
    path: a stage run is spawned in a tmux pane, and tmux refused the whole
    `new-session` command past its imsg limit (measured 2026-10-24: 16 000 chars
    accepted, 20 000 → `tmux said: command too long`). So every orchestrated
    cursor run died at spawn with a 65 KB argv, and no stage ever started
    (lg-external-harness-1488). The CLI reads the prompt on stdin when no
    positional is given, which both transports can supply: `agent_spawn` writes
    `stdin_prompt` to the run's prompt file and the wrapper redirects from it,
    and a handoff gets `stdin_file` rendered into its pasteable command.
    """
    output_format = os.environ.get("LOREGARDEN_CURSOR_OUTPUT_FORMAT", settings.cursor_output_format)
    argv = [
        _bin("cursor-agent", "LOREGARDEN_CURSOR_BIN"),
        "agent",
        "-p",
        "--output-format",
        output_format,
        "--workspace",
        str(workspace_root),
        "--plugin-dir",
        str(_CURSOR_GUARD_PLUGIN),
    ]
    # Partial deltas only apply with print + stream-json; skip when the operator
    # forces text (or another format) via LOREGARDEN_CURSOR_OUTPUT_FORMAT.
    if output_format == "stream-json":
        fmt_idx = argv.index("--output-format")
        argv.insert(fmt_idx + 2, "--stream-partial-output")
    _append_model_flag(argv, cursor_model)
    if permission_bypass_enabled():
        argv[3:3] = ["--trust", "--force"]
    extra = os.environ.get("LOREGARDEN_CURSOR_AGENT_ARGS")
    if extra:
        argv[2:2] = shlex.split(extra)
    append_mcp_cli_args(argv, adapter="cursor", orchestrated=orchestrated)
    user_prompt = os.environ.get("LOREGARDEN_CURSOR_USER_PROMPT", DEFAULT_CURSOR_USER_PROMPT)
    stdin_prompt = f"{user_prompt}{prompt}"
    if prompt_file is not None:
        # Handoff: nothing supervises the pasted command, so `prompt_file` is
        # the writer `agent_spawn` is on the live path. The text is identical on
        # both paths — `stdin_prompt` says what travels, `stdin_file` where the
        # rendered command reads it from.
        return CliInvocation(
            argv=argv,
            stdin_prompt=stdin_prompt,
            use_prompt_file=True,
            stdin_file=str(prompt_file),
            adapter="cursor",
            cwd=str(workspace_root),
        )
    return CliInvocation(
        argv=argv,
        stdin_prompt=stdin_prompt,
        adapter="cursor",
        cwd=str(workspace_root),
    )


def cursor_resume_invocation(
    invocation: CliInvocation, *, session_id: str, prompt: str
) -> CliInvocation:
    """`invocation` again, continuing cursor session `session_id` with `prompt`.

    Every flag of the original stage run is kept (workspace, model, permission,
    MCP), so the resumed turn runs under the same terms. Only the prompt — which
    rides on stdin, so argv is untouched but for `--resume` — changes.

    The resumed run gets its own prompt file (`report_resume` spawns it under a
    `-resume` run code), so replacing `stdin_prompt` is the whole of it.
    """
    argv = list(invocation.argv)
    after_print = argv.index("-p") + 1
    argv[after_print:after_print] = ["--resume", session_id]
    return replace(invocation, argv=argv, stdin_prompt=prompt, resume_session_id=session_id)


def claude_resume_invocation(
    invocation: CliInvocation,
    *,
    session_id: str,
    prompt: str,
    system_prompt_file: Path | None = None,
) -> CliInvocation:
    """`invocation` again, continuing claude session `session_id` with `prompt`.

    Every flag is kept, the stage prompt in ``--append-system-prompt-file``
    included: a system prompt is not part of a session's history, so a resumed
    turn without it would lose the stage contract. ``system_prompt_file``, when
    given, replaces that file: it is the prompt the session started under
    (`session_prompt`), and passing it back unchanged keeps the session's cached
    history valid. Print mode replaces the fixed user prompt with ``prompt``;
    interactive mode leaves argv's prompt alone, since the permission bridge
    sends ``prompt`` as the session's next message.
    """
    argv = list(invocation.argv)
    if system_prompt_file is not None:
        argv[argv.index("--append-system-prompt-file") + 1] = str(system_prompt_file)
    if not invocation.interactive:
        user_prompt = argv.index("--append-system-prompt-file") + 2
        argv[user_prompt] = prompt
        after_print = argv.index("-p") + 1
        argv[after_print:after_print] = ["--resume", session_id]
        return replace(invocation, argv=argv, resume_session_id=session_id)
    return replace(invocation, argv=[*argv, "--resume", session_id], resume_session_id=session_id)


#: Why each executing adapter's session cannot be continued by a later run, or
#: "" when it can (`rework_resume`). Every adapter but `DEFAULT` declares one;
#: `test_rework_resume` fails when a new adapter does not.
SESSION_RESUME_UNSUPPORTED: dict[CliAdapter, str] = {
    CliAdapter.CLAUDE: "",
    CliAdapter.CURSOR: "",
    CliAdapter.CODEX: "codex sessions are not resumed by this control plane (`codex exec resume` is not wired)",
    CliAdapter.OPENCODE: "opencode sessions are not resumed by this control plane (`--session` is not wired)",
    CliAdapter.LMSTUDIO: "the LM Studio runner keeps no session between runs",
    CliAdapter.LOCAL: "the local runner has no CLI session",
}


def session_resume_unsupported(adapter: str) -> str:
    """Why `adapter`'s session cannot be resumed, or "" when it can."""
    try:
        return SESSION_RESUME_UNSUPPORTED[CliAdapter(adapter)]
    except (ValueError, KeyError):
        return f"adapter {adapter!r} declares no session resume"


def session_resume_invocation(
    invocation: CliInvocation,
    *,
    session_id: str,
    prompt: str,
    system_prompt_file: Path | None = None,
) -> CliInvocation:
    """`invocation` continuing session `session_id` with `prompt` as the next turn.

    ``system_prompt_file`` applies to claude only: cursor takes the stage prompt
    as the session's first message, which is already part of its history.
    """
    if invocation.adapter == CliAdapter.CLAUDE:
        return claude_resume_invocation(
            invocation,
            session_id=session_id,
            prompt=prompt,
            system_prompt_file=system_prompt_file,
        )
    if invocation.adapter == CliAdapter.CURSOR:
        return cursor_resume_invocation(invocation, session_id=session_id, prompt=prompt)
    raise ValueError(session_resume_unsupported(invocation.adapter))


def claude_stage_ask_invocation(
    *,
    session_id: str,
    prompt: str,
    cwd: Path,
    system_prompt_file: Path | None,
    model: str,
    max_budget_usd: str,
) -> CliInvocation:
    """A one-turn question to claude session `session_id`, in a fork, read-only.

    For `services.stage_ask`. ``--fork-session`` gives the turn a new session id,
    so the asked run's own transcript is never appended to. ``system_prompt_file``
    is the prompt that session started under (`session_prompt`) and ``model`` the
    one it ran on: both are part of the cache prefix. The turn keeps
    ``STAGE_ASK_CLI_TOOLS`` and nothing else: every other CLI tool is removed
    (``--disallowedTools``), no MCP server is loaded (``--strict-mcp-config``
    with no config), and ``dontAsk`` refuses anything not on the allowlist. The
    prompt goes before the variadic tool flags, which would swallow it after.
    """
    argv = [
        _bin("claude", "LOREGARDEN_CLAUDE_BIN"),
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--resume",
        session_id,
        "--fork-session",
    ]
    if system_prompt_file is not None:
        argv.extend(["--append-system-prompt-file", str(system_prompt_file)])
    argv.extend(
        [
            prompt,
            "--permission-mode",
            "dontAsk",
            "--strict-mcp-config",
            "--max-budget-usd",
            max_budget_usd,
        ]
    )
    _append_model_flag(argv, model)
    argv.extend(
        [
            "--allowedTools",
            ",".join(sorted(tool.value for tool in STAGE_ASK_CLI_TOOLS)),
            "--disallowedTools",
            ",".join(sorted(tool.value for tool in CliTool if tool not in STAGE_ASK_CLI_TOOLS)),
        ]
    )
    return CliInvocation(
        argv=argv,
        adapter=CliAdapter.CLAUDE.value,
        cwd=str(cwd),
        resume_session_id=session_id,
        model=model,
    )


def ran_on_claude(command: str) -> bool:
    """Whether a run's recorded command (`AgentRun.command`) invoked the claude CLI.

    The command is the run's argv joined by spaces, so its first word is the
    binary. A terminal handoff's ``[terminal-handoff]`` prefix is not one.
    """
    binary = command.split(" ", 1)[0]
    return bool(binary) and Path(binary).name == Path(_bin("claude", "LOREGARDEN_CLAUDE_BIN")).name


DEFAULT_OPENCODE_USER_PROMPT = (
    "Execute the Loregarden stage task in the attached prompt file. "
    "Work in the workspace directory and complete the stage deliverables."
)


def _opencode_invocation(
    *,
    prompt: str,
    workspace_root: Path,
    opencode_model: str = "",
    opencode_effort: str = "",
    orchestrated: bool = False,
    run_id: str = "",
    read_only: bool = False,
    prompt_file: Path | None = None,
) -> CliInvocation:
    """`opencode run` in JSON-event mode, for stage runs and one-shot chat alike.

    ``--format json`` is opencode's stream-json equivalent: NDJSON events land on
    stdout as tools fire, which is what keeps print mode's idle timeout from
    treating a long turn as a hung process (see `_codex_invocation`).

    The prompt goes over stdin rather than as the positional ``message``. A stage
    prompt runs tens of KB, which is argv-length territory, and opencode reads
    stdin when no message is given. ``prompt_file`` switches that to ``--file``
    plus a short message, for a terminal handoff: the rendered command is a
    single pasteable line with no stdin producer to lose.

    ``--variant`` is opencode's effort control. Unlike `claude --effort`, a value
    the selected model does not define is ignored rather than rejected, so it is
    forwarded without gating on a per-model support table the way cursor's
    bracket parameter must be.
    """
    argv = [
        _bin("opencode", "LOREGARDEN_OPENCODE_BIN"),
        "run",
        "--format",
        "json",
        "--dir",
        str(workspace_root),
    ]
    if opencode_model:
        argv.extend(["--model", opencode_model])
    if opencode_effort:
        argv.extend(["--variant", opencode_effort])
    # opencode's own permission prompts have no headless surface: unanswered,
    # every write becomes a denial the agent reports as a failed stage. Read-only
    # callers get the CLI's defaults instead, which is what "ask" means here.
    #
    # `--auto` is opencode's flag for this (opencode.ai/docs/cli). It is NOT
    # `--dangerously-skip-permissions`, which belongs to Claude Code and which
    # this passed until now — an unknown flag to `opencode run`, so the bypass
    # never took and every write met a prompt nobody could answer. Explicit
    # deny rules still apply under `--auto`.
    if not read_only and permission_bypass_enabled():
        argv.append("--auto")
    extra = os.environ.get("LOREGARDEN_OPENCODE_ARGS")
    if extra:
        argv[2:2] = shlex.split(extra)
    env = mcp_cli_env(adapter="opencode", orchestrated=orchestrated, run_id=run_id)
    if prompt_file is not None:
        argv.extend(
            [
                "--file",
                str(prompt_file),
                os.environ.get("LOREGARDEN_OPENCODE_USER_PROMPT", DEFAULT_OPENCODE_USER_PROMPT),
            ]
        )
        return CliInvocation(
            argv=argv,
            use_prompt_file=True,
            adapter="opencode",
            cwd=str(workspace_root),
            env=env,
        )
    return CliInvocation(
        argv=argv,
        stdin_prompt=prompt,
        adapter="opencode",
        cwd=str(workspace_root),
        env=env,
    )


def _local_invocation(*, agent_id: str, skill_name: str, prompt_file: Path) -> CliInvocation:
    return CliInvocation(
        argv=[
            sys.executable,
            "-m",
            "loregarden.agents.executors.local_runner",
            "--agent-id",
            agent_id,
            "--skill",
            skill_name,
            "--prompt-file",
            str(prompt_file),
        ],
        adapter="local",
    )


def _lmstudio_invocation(
    *,
    prompt_file: Path,
    workspace_root: Path,
    base_url: str,
    model: str,
    effort: str = "",
    run_id: str = "",
    workspace_slug: str = "",
    granted_tools: list[str] | None = None,
    max_iterations: int = 1,
) -> CliInvocation:
    argv = [
        sys.executable,
        "-m",
        "loregarden.agents.executors.lmstudio_runner",
        "--max-iterations",
        str(max_iterations),
        "--prompt-file",
        str(prompt_file),
        "--base-url",
        base_url,
    ]
    if model:
        argv.extend(["--model", model])
    if effort:
        argv.extend(["--effort", effort])
    # Token/stream output (and tool-round heartbeats in the runner) keep
    # print-mode's idle budget alive — same role as Claude partial messages
    # and Codex ``--json``. Opt out with LOREGARDEN_LMSTUDIO_STREAM=0.
    stream_off = os.environ.get("LOREGARDEN_LMSTUDIO_STREAM", "1").lower() in {
        "0",
        "false",
        "no",
    }
    if not stream_off:
        argv.append("--stream")
    # LM Studio speaks no MCP of its own, so the runner is told where the
    # endpoint is and which run it belongs to. Passed as argv rather than env:
    # the subprocess inherits this process's environment, which is shared with
    # every concurrently running ticket.
    if run_id:
        argv.extend(["--mcp-url", resolve_mcp_url(), "--run-id", run_id])
        if workspace_slug:
            argv.extend(["--workspace-slug", workspace_slug])
        if granted_tools:
            argv.extend(["--tools", ",".join(granted_tools)])
    return CliInvocation(
        argv=argv,
        use_prompt_file=True,
        adapter="lmstudio",
        cwd=str(workspace_root),
    )


def resolve_cli_invocation(
    *,
    agent_id: str,
    prompt: str,
    prompt_file: Path,
    skill_name: str,
    workspace_root: Path,
    workspace=None,
    resume_session_id: str = "",
    ticket_adapter: str = "default",
    ticket_claude_model: str = "",
    ticket_cursor_model: str = "",
    ticket_codex_model: str = "",
    ticket_lmstudio_model: str = "",
    ticket_opencode_model: str = "",
    ticket_claude_effort: str = "",
    ticket_cursor_effort: str = "",
    ticket_lmstudio_effort: str = "",
    ticket_opencode_effort: str = "",
    stage_model: str = "",
    agent_model: str = "",
    run_id: str = "",
    workspace_slug: str = "",
    granted_tools: list[str] | None = None,
    db_session=None,
    selected_adapter: str = "",
    fallback_model: str = "",
    fallback_effort: str = "",
) -> CliInvocation:
    """Resolve subprocess argv. Agents are adapters — no orchestration logic here.

    ``selected_adapter`` is the provider a stage dispatch already chose, with its
    chain-entry pins (`provider_fallback.resolve_dispatch_choice`); "" resolves here.
    """
    override = _env_command_override(
        agent_id=agent_id,
        prompt=prompt,
        prompt_file=prompt_file,
        skill_name=skill_name,
        workspace_root=workspace_root,
    )
    if override is not None:
        return _as_supervised(override, run_id)

    selected = selected_adapter or resolve_effective_adapter(
        workspace=workspace, ticket_adapter=ticket_adapter, agent_id=agent_id
    )
    _warn_if_stash_unguarded(selected)
    pins_apply = adapter_model_pins_apply(pin_adapter=CliAdapter.CLAUDE, selected_adapter=selected)
    model = resolve_model_for_adapter(
        selected,
        workspace,
        ticket_model=ticket_model_for_adapter(
            selected,
            claude_model=ticket_claude_model,
            cursor_model=ticket_cursor_model,
            codex_model=ticket_codex_model,
            lmstudio_model=ticket_lmstudio_model,
            opencode_model=ticket_opencode_model,
        ),
        stage_model=stage_model if pins_apply else "",
        agent_model=agent_model if pins_apply else "",
        fallback_model=fallback_model,
    )
    effort = resolve_effort_for_adapter(
        selected,
        workspace,
        ticket_effort=ticket_effort_for_adapter(
            selected,
            claude_effort=ticket_claude_effort,
            cursor_effort=ticket_cursor_effort,
            lmstudio_effort=ticket_lmstudio_effort,
            opencode_effort=ticket_opencode_effort,
        ),
        fallback_effort=fallback_effort,
    )

    if selected == CliAdapter.LOCAL:
        invocation = _local_invocation(
            agent_id=agent_id,
            skill_name=skill_name,
            prompt_file=prompt_file,
        )
    elif selected == CliAdapter.CLAUDE and not permission_bypass_enabled():
        invocation = build_interactive_invocation(
            adapter=selected,
            db_session=db_session,
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            resume_session_id=resume_session_id,
            claude_model=model,
            claude_effort=effort,
            run_id=run_id,
            require_stage_report=True,
        )
    elif selected == CliAdapter.CLAUDE:
        invocation = _claude_print_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            claude_model=model,
            claude_effort=effort,
            run_id=run_id,
        )
    elif selected == CliAdapter.CURSOR:
        invocation = _cursor_print_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            cursor_model=apply_cursor_effort(model, effort),
            orchestrated=True,
        )
    elif selected == CliAdapter.CODEX:
        invocation = _codex_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            codex_model=model,
            orchestrated=True,
            run_id=run_id,
        )
    elif selected == CliAdapter.LMSTUDIO:
        invocation = _lmstudio_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            base_url=resolve_lmstudio_base_url(workspace),
            model=model,
            effort=effort,
            run_id=run_id,
            workspace_slug=workspace_slug,
            granted_tools=granted_tools,
            max_iterations=resolve_lmstudio_max_iterations(workspace),
        )
    elif selected == CliAdapter.OPENCODE:
        invocation = _opencode_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            opencode_model=model,
            opencode_effort=effort,
            orchestrated=True,
            run_id=run_id,
        )
    else:
        raise ValueError(f"Unknown CLI adapter: {selected}")

    # Stamped once here rather than in each builder: what was pinned is the same
    # question for every adapter, and the builders differ only in how they spell
    # it on the command line. `model` is the bare id — cursor's argv folds effort
    # into it, but the record keeps the two apart so both are queryable.
    return _as_supervised(replace(invocation, model=model, effort=effort), run_id)


def _as_supervised(invocation: CliInvocation, run_id: str) -> CliInvocation:
    """Mark ``invocation``'s process as supervised run ``run_id``.

    Every adapter, not only the ones whose MCP config carries the flag: an agent
    that falls back to ``loregarden mcp call`` from its own shell is still this
    run, and the CLI reads the same variables. Without them 2,842 of 2,843 CLI
    calls from stage runs (30 days to 2026-09-30) ran under the chat policy.
    """
    return replace(invocation, env={**invocation.env, **supervised_run_env(run_id)})


def _claude_triage_invocation(
    *,
    prompt_file: Path,
    workspace_root: Path,
    triage_user_prompt: str,
    model: str,
    effort: str,
    read_only: bool,
    extra_dirs: Sequence[Path | str],
    stream_json: bool,
    tool_flags: Sequence[str] = (),
    granted_servers: Sequence[str] | None = None,
    db_session=None,
    chat_run_id: str = "",
) -> CliInvocation:
    """Claude's one-shot chat invocation — see ``build_triage_invocation``.

    Falls back to `haiku` rather than the workspace pin: a chat turn is short and
    latency-visible, and the caller has not asked for stage-grade reasoning.

    This path runs with no permission bridge on the other end, so ``tool_flags``
    is the *only* thing that can constrain what the turn reaches — which is why
    the flags are threaded here as well as into the interactive builder.
    """
    triage_model = os.environ.get("LOREGARDEN_TRIAGE_CLAUDE_MODEL", "").strip() or model or "haiku"
    argv = [_bin("claude", "LOREGARDEN_CLAUDE_BIN"), "-p"]
    if stream_json:
        # `--verbose` is required alongside stream-json for `-p`, and partial
        # messages are the whole point: without them a thinking block lands
        # finished, which is not streaming.
        argv.extend(["--verbose", "--include-partial-messages"])
    argv.extend(
        [
            "--output-format",
            "stream-json" if stream_json else "text",
            "--permission-mode",
            (
                "plan"
                if read_only
                else os.environ.get("LOREGARDEN_TRIAGE_PERMISSION_MODE", "bypassPermissions")
            ),
            "--append-system-prompt-file",
            str(prompt_file),
            # The bare positional stays ahead of the flag block below. Claude's
            # parser resolves --mcp-config's value to whichever bare positional
            # comes *last* in argv, so a prompt appended after it is mistaken for
            # the config path (same ordering as _claude_terminal_handoff_invocation).
            triage_user_prompt,
        ]
    )
    for extra in extra_dirs:
        argv.extend(["--add-dir", str(extra)])
    _append_model_flag(argv, triage_model)
    _append_claude_effort_flag(argv, effort)
    argv.extend(["--settings", chat_hook_settings()])
    argv.extend(tool_flags)
    # Chat/studio oneshot — not a pipeline stage. Keep create_ticket open.
    append_mcp_cli_args(
        argv,
        adapter="claude",
        session=db_session,
        orchestrated=False,
        granted_servers=granted_servers,
        chat_run_id=chat_run_id,
    )
    return CliInvocation(
        argv=argv,
        env=chat_turn_env(chat_run_id),
        use_prompt_file=True,
        adapter="claude",
        cwd=str(workspace_root),
    )


def build_triage_invocation(
    *,
    agent_id: str,
    adapter: str,
    prompt: str,
    prompt_file: Path,
    skill_name: str,
    workspace_root: Path,
    workspace=None,
    user_prompt: str | None = None,
    run_id: str = "",
    workspace_slug: str = "",
    granted_tools: list[str] | None = None,
    read_only: bool = False,
    extra_dirs: Sequence[Path | str] = (),
    stream_json: bool = False,
    tool_grants: StudioAgentToolGrants | None = None,
    mcp_tools: Sequence[str] = (),
    mcp_enabled: bool = True,
    surface: ChatSurface = ChatSurface.HOME,
    db_session=None,
) -> CliInvocation:
    """One-shot, non-interactive CLI for the triage chat channel.

    Stage runs use stream-json + the permission bridge; this returns the reply
    from stdout when the process exits.

    `stream_json` asks the CLI for NDJSON events instead of a block of text, so
    a caller reading stdout incrementally can show the agent's reasoning while
    it works. It changes what stdout looks like, not what the turn returns —
    `extract_triage_reply` reads either. Claude and Cursor use this flag for
    partial output; Codex and opencode already emit NDJSON regardless (Codex at
    completed-message granularity). Other adapters may treat it as a no-op, so
    callers still treat streaming as a bonus rather than something to depend on.

    ``run_id`` / ``granted_tools`` matter for LM Studio only: that runner has no
    native MCP, so the subprocess needs the control-plane endpoint + tool grant.
    Claude/Cursor CLIs configure MCP themselves.
    `extra_dirs` grants read access to directories outside the workspace root — the
    ticket studio uses it to hand the scoper a cloned reference repo. Only the
    claude adapter can express this, so callers that need it must check the
    effective adapter first rather than assume the grant took.
    """
    override = _env_command_override(
        agent_id=agent_id,
        prompt=prompt,
        prompt_file=prompt_file,
        skill_name=skill_name,
        workspace_root=workspace_root,
    )
    if override is not None:
        return override

    selected = (adapter or "").strip() or resolve_effective_adapter(workspace=workspace)
    _warn_if_stash_unguarded(selected)
    # `adapter` is the already-selected harness (chat callers resolve first).
    # Empty means re-resolve: env → ticket → workspace → process default.
    model = resolve_model_for_adapter(selected, workspace)
    effort = resolve_effort_for_adapter(selected, workspace)
    triage_user_prompt = user_prompt or os.environ.get(
        "LOREGARDEN_TRIAGE_USER_PROMPT", DEFAULT_TRIAGE_USER_PROMPT
    )

    if selected == CliAdapter.LOCAL:
        return _local_invocation(
            agent_id=agent_id,
            skill_name=skill_name,
            prompt_file=prompt_file,
        )

    if selected == CliAdapter.CLAUDE:
        return _claude_triage_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            triage_user_prompt=triage_user_prompt,
            model=model,
            effort=effort,
            read_only=read_only,
            extra_dirs=extra_dirs,
            stream_json=stream_json,
            tool_flags=claude_tool_flags(
                tool_grants,
                mcp_tools=list(mcp_tools),
                mcp_enabled=mcp_enabled,
                surface=surface,
                interactive=not read_only,
                agent_slug=agent_id,
            ),
            granted_servers=(list(tool_grants.mcp_servers) or None) if tool_grants else None,
            db_session=db_session,
            chat_run_id=run_id,
        )

    if selected == CliAdapter.CURSOR:
        argv = [
            _bin("cursor-agent", "LOREGARDEN_CURSOR_BIN"),
            "agent",
            "-p",
            "--output-format",
            "stream-json" if stream_json else "text",
            "--trust",
        ]
        if stream_json:
            # Cursor's token deltas ride on `--stream-partial-output`, which is
            # only legal with stream-json (see `_cursor_print_invocation`).
            argv.append("--stream-partial-output")
        if read_only:
            argv.extend(["--mode", "ask"])
        else:
            argv.append("--force")
        argv.extend(
            [
                "--workspace",
                str(workspace_root),
                "--plugin-dir",
                str(_CURSOR_GUARD_PLUGIN),
                f"{triage_user_prompt}\n\n{prompt}",
            ]
        )
        _append_model_flag(argv, apply_cursor_effort(model, effort))
        extra = os.environ.get("LOREGARDEN_CURSOR_AGENT_ARGS")
        if extra:
            argv[2:2] = shlex.split(extra)
        append_mcp_cli_args(argv, adapter="cursor", orchestrated=False)
        return CliInvocation(argv=argv, adapter="cursor", cwd=str(workspace_root))

    if selected == CliAdapter.CODEX:
        invocation = _codex_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            codex_model=model,
            orchestrated=False,
            grant_git_dirs=not read_only,
            chat_run_id=run_id,
        )
        # Explicit either way: omiting -s leaves Codex on whatever ~/.codex says,
        # which is how advisory Home turns accidentally stayed read-only forever
        # (or writable without wanting to). Pin the policy to the caller's intent.
        sandbox = "read-only" if read_only else "workspace-write"
        invocation.argv[2:2] = ["--sandbox", sandbox]
        return invocation

    if selected == CliAdapter.LMSTUDIO:
        return _lmstudio_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            base_url=resolve_lmstudio_base_url(workspace),
            model=model,
            effort=effort,
            run_id="" if read_only else run_id,
            workspace_slug=workspace_slug,
            granted_tools=[] if read_only else granted_tools,
        )

    if selected == CliAdapter.OPENCODE:
        return _opencode_invocation(
            prompt=f"{triage_user_prompt}\n\n{prompt}",
            workspace_root=workspace_root,
            opencode_model=model,
            opencode_effort=effort,
            read_only=read_only,
        )

    raise ValueError(f"Unknown CLI adapter for triage: {selected}")
