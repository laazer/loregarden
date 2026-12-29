"""Claude Code invocations: bridged stage runs, print-mode runs, resumes, the
read-only stage ask, terminal handoffs and one-shot chat turns.
"""

import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from loregarden.agents.cli_hook_settings import (
    chat_hook_settings,
    claude_permission_mode,
    stage_run_hook_settings,
)
from loregarden.agents.cli_invocation import (
    ISOLATED_CLAUDE_ENV,
    CliInvocation,
    append_claude_effort_flag,
    append_model_flag,
    cli_bin,
)
from loregarden.agents.cli_tool_ids import STAGE_ASK_CLI_TOOLS
from loregarden.agents.mcp_context import (
    append_mcp_cli_args,
    chat_turn_env,
)
from loregarden.agents.tool_grants import claude_tool_flags
from loregarden.config import settings
from loregarden.models.domain import ChatSurface, CliAdapter
from loregarden.models.domain.enums import CliTool
from loregarden.models.domain.schemas import StudioAgentToolGrants
from loregarden.services.cli_settings import DEFAULT_CHAT_CLAUDE_MODEL

DEFAULT_CLAUDE_USER_PROMPT = (
    "Execute the Loregarden stage task described in the appended system prompt. "
    "Work in the workspace directory and complete the stage deliverables."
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
    `services.runs.run_steering`), so it cannot be driven this way at all — cursor
    stage runs go through `cursor_print_invocation` regardless of permission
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
            cli_bin("claude", "LOREGARDEN_CLAUDE_BIN"),
            "--output-format",
            "stream-json",
            "--input-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            claude_permission_mode(),
            "--permission-prompt-tool",
            "stdio",
            "--add-dir",
            cwd,
            "--append-system-prompt-file",
            str(prompt_file),
        ]
        if partial_messages:
            argv.append("--include-partial-messages")
        append_model_flag(argv, claude_model)
        append_claude_effort_flag(argv, claude_effort)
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
            isolate_in=workspace_root,
        )
        return CliInvocation(
            argv=argv,
            env={**ISOLATED_CLAUDE_ENV, **({} if orchestrated else chat_turn_env(chat_run_id))},
            interactive=True,
            adapter="claude",
            cwd=cwd,
            resume_session_id=resume_session_id,
            use_prompt_file=True,
        )

    raise ValueError(f"Interactive invocation unsupported for adapter: {adapter}")


def claude_terminal_handoff_invocation(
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
        cli_bin("claude", "LOREGARDEN_CLAUDE_BIN"),
        "--add-dir",
        cwd,
        "--append-system-prompt-file",
        str(prompt_file),
        # A trailing positional prompt is submitted as the session's first message even in
        # interactive mode — without it, claude opens an empty REPL and waits for the human
        # to type something instead of starting on the stage immediately. This must come
        # before --model/--mcp-config below: claude's arg parser mis-resolves --mcp-config's
        # value to whichever bare positional comes *last* in argv, so a positional dropped in
        # after --mcp-config gets mistaken for its value. A constant this short is safe in
        # argv; a stage run's prompts travel on stdin instead (`claude_print_invocation`).
        os.environ.get("LOREGARDEN_CLAUDE_USER_PROMPT", DEFAULT_CLAUDE_USER_PROMPT),
    ]
    append_model_flag(argv, claude_model)
    append_claude_effort_flag(argv, claude_effort)
    append_mcp_cli_args(argv, adapter="claude")
    return CliInvocation(
        argv=argv,
        interactive=True,
        adapter="claude",
        cwd=cwd,
        use_prompt_file=True,
    )


def claude_print_invocation(
    *,
    prompt_file: Path,
    workspace_root: Path,
    claude_model: str = "",
    claude_effort: str = "",
    run_id: str = "",
) -> CliInvocation:
    """A detached `claude -p` stage run.

    **The user prompt travels on stdin, never in argv**, for the reason
    `cursor_print_invocation` gives: a stage run is spawned in a tmux pane, and
    tmux refuses a `new-session` command past ~16-20k characters. The fresh
    turn's prompt is a short constant, but `claude_resume_invocation` puts a
    rework round's accumulated feedback in the same place, and five rounds of
    it took blob-sprite-studio-224's visual-review resume to a 25 924-character
    command that died at spawn (`tmux said: command too long`). `claude -p`
    reads its prompt from stdin when no positional is given; `agent_spawn`
    writes `stdin_prompt` to the run's prompt file and the wrapper redirects
    from it. The system prompt already travels as a file.
    """
    output_format = os.environ.get("LOREGARDEN_CLAUDE_OUTPUT_FORMAT", settings.claude_output_format)
    argv = [
        cli_bin("claude", "LOREGARDEN_CLAUDE_BIN"),
        "-p",
        "--output-format",
        output_format,
        "--permission-mode",
        claude_permission_mode(),
        "--add-dir",
        str(workspace_root),
        "--append-system-prompt-file",
        str(prompt_file),
    ]
    if output_format == "stream-json":
        # `-p --output-format stream-json` requires verbose mode, and partial
        # messages provide the stdout heartbeat print mode relies on.
        argv[2:2] = ["--verbose", "--include-partial-messages"]
    append_model_flag(argv, claude_model)
    append_claude_effort_flag(argv, claude_effort)
    argv.extend(["--settings", stage_run_hook_settings(stage_report=True)])
    append_mcp_cli_args(
        argv, adapter="claude", orchestrated=True, run_id=run_id, isolate_in=workspace_root
    )
    return CliInvocation(
        argv=argv,
        stdin_prompt=os.environ.get("LOREGARDEN_CLAUDE_USER_PROMPT", DEFAULT_CLAUDE_USER_PROMPT),
        env=dict(ISOLATED_CLAUDE_ENV),
        use_prompt_file=True,
        adapter="claude",
        cwd=str(workspace_root),
    )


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
    history valid. Print mode replaces the fixed user prompt with ``prompt`` on
    stdin, never in argv: ``prompt`` is every earlier round's rework feedback,
    which grows past tmux's command limit (see `claude_print_invocation`).
    Interactive mode leaves argv alone, since the permission bridge sends
    ``prompt`` as the session's next message.
    """
    argv = list(invocation.argv)
    if system_prompt_file is not None:
        argv[argv.index("--append-system-prompt-file") + 1] = str(system_prompt_file)
    if not invocation.interactive:
        after_print = argv.index("-p") + 1
        argv[after_print:after_print] = ["--resume", session_id]
        return replace(invocation, argv=argv, stdin_prompt=prompt, resume_session_id=session_id)
    return replace(invocation, argv=[*argv, "--resume", session_id], resume_session_id=session_id)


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

    For `services.stages.stage_ask`. ``--fork-session`` gives the turn a new session id,
    so the asked run's own transcript is never appended to. ``system_prompt_file``
    is the prompt that session started under (`session_prompt`) and ``model`` the
    one it ran on: both are part of the cache prefix. The turn keeps
    ``STAGE_ASK_CLI_TOOLS`` and nothing else: every other CLI tool is removed
    (``--disallowedTools``), no MCP server is loaded (``--strict-mcp-config``
    with no config), and ``dontAsk`` refuses anything not on the allowlist. The
    prompt travels on stdin (``stdin_prompt``), like every other orchestrated
    claude prompt, so no variadic tool flag can swallow it and no length can
    push the command past a launcher's limit.
    """
    argv = [
        cli_bin("claude", "LOREGARDEN_CLAUDE_BIN"),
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
            "--permission-mode",
            "dontAsk",
            "--strict-mcp-config",
            "--max-budget-usd",
            max_budget_usd,
        ]
    )
    append_model_flag(argv, model)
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
        stdin_prompt=prompt,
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
    return (
        bool(binary) and Path(binary).name == Path(cli_bin("claude", "LOREGARDEN_CLAUDE_BIN")).name
    )


def claude_triage_invocation(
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
    hold_for_background: bool = False,
) -> CliInvocation:
    """Claude's one-shot chat invocation — see ``build_triage_invocation``.

    Falls back to `DEFAULT_CHAT_CLAUDE_MODEL` when nothing named a model.

    This path runs with no permission bridge on the other end, so ``tool_flags``
    is the *only* thing that can constrain what the turn reaches — which is why
    the flags are threaded here as well as into the interactive builder.
    """
    triage_model = (
        os.environ.get("LOREGARDEN_TRIAGE_CLAUDE_MODEL", "").strip()
        or model
        or DEFAULT_CHAT_CLAUDE_MODEL
    )
    argv = [cli_bin("claude", "LOREGARDEN_CLAUDE_BIN"), "-p"]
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
            # the config path (same ordering as claude_terminal_handoff_invocation).
            triage_user_prompt,
        ]
    )
    for extra in extra_dirs:
        argv.extend(["--add-dir", str(extra)])
    append_model_flag(argv, triage_model)
    append_claude_effort_flag(argv, effort)
    argv.extend(["--settings", chat_hook_settings(hold_for_background=hold_for_background)])
    argv.extend(tool_flags)
    # Chat/studio oneshot — not a pipeline stage. Keep create_ticket open.
    append_mcp_cli_args(
        argv,
        adapter="claude",
        session=db_session,
        orchestrated=False,
        granted_servers=granted_servers,
        chat_run_id=chat_run_id,
        isolate_in=workspace_root,
    )
    return CliInvocation(
        argv=argv,
        env={**ISOLATED_CLAUDE_ENV, **chat_turn_env(chat_run_id)},
        use_prompt_file=True,
        adapter="claude",
        cwd=str(workspace_root),
        # `triage_model`, not `model`: the fallback chain above runs AFTER the
        # resolver, so these are the two values a run row can carry and they
        # differ. `record_usage` writes `invocation.model` as fact when the CLI
        # reported no usage event, and a turn killed before its `result` event
        # has nothing else — so this has to be what `append_model_flag` put in
        # argv, including the default this builder chose itself.
        model=triage_model,
        effort=effort,
    )
