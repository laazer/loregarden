"""Which CLI runs a turn, and how: the adapter dispatch for stage runs, terminal
handoffs, one-shot chat turns and session resumes.

Each provider's argv lives in its own module (`cli_claude`, `cli_cursor`,
`cli_codex`, `cli_opencode`, `cli_local_runners`); the value they build and its
environment are in `cli_invocation`. This module only chooses among them."""

import os
import shlex
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from loregarden.agents.cli_claude import (
    build_interactive_invocation,
    claude_print_invocation,
    claude_resume_invocation,
    claude_terminal_handoff_invocation,
    claude_triage_invocation,
)
from loregarden.agents.cli_codex import codex_invocation
from loregarden.agents.cli_cursor import (
    cursor_print_invocation,
    cursor_resume_invocation,
    cursor_triage_invocation,
)
from loregarden.agents.cli_hook_settings import (
    STAGE_REPORT_HOOK_TIMEOUT_SECONDS,
    STASH_GUARD_UNSUPPORTED,
    chat_hook_settings,
    permission_bypass_enabled,
    stage_report_hook_settings,
    stage_run_hook_settings,
    warn_if_stash_unguarded,
)
from loregarden.agents.cli_invocation import (
    CliInvocation,
    env_command_override,
)
from loregarden.agents.cli_local_runners import lmstudio_invocation, local_invocation
from loregarden.agents.cli_opencode import opencode_invocation
from loregarden.agents.mcp_context import (
    resolve_api_base_url,
    supervised_run_env,
)
from loregarden.agents.tool_grants import claude_tool_flags
from loregarden.models.domain import ChatSurface, CliAdapter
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

__all__ = [  # re-exported from cli_hook_settings; see its docstring
    "STAGE_REPORT_HOOK_TIMEOUT_SECONDS",
    "STASH_GUARD_UNSUPPORTED",
    "chat_hook_settings",
    "permission_bypass_enabled",
    "stage_report_hook_settings",
    "stage_run_hook_settings",
]

DEFAULT_TRIAGE_USER_PROMPT = (
    "Reply to the operator based on the ticket context in the system prompt. "
    "Be concise and actionable."
)


DEFAULT_BRANCH_TRIAGE_USER_PROMPT = (
    "Execute the operator's request in the workspace repository. "
    "Run git and shell commands when needed, then report what you did and relevant output."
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
    override = env_command_override(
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
        return claude_terminal_handoff_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            claude_model=model,
            claude_effort=effort,
        )

    if selected == CliAdapter.CURSOR:
        return cursor_print_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            cursor_model=apply_cursor_effort(model, effort),
            prompt_file=prompt_file,
        )

    if selected == CliAdapter.CODEX:
        return codex_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            codex_model=model,
        )

    if selected == CliAdapter.OPENCODE:
        return opencode_invocation(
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
    override = env_command_override(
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
    warn_if_stash_unguarded(selected)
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
        invocation = local_invocation(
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
        invocation = claude_print_invocation(
            prompt_file=prompt_file,
            workspace_root=workspace_root,
            claude_model=model,
            claude_effort=effort,
            run_id=run_id,
        )
    elif selected == CliAdapter.CURSOR:
        invocation = cursor_print_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            cursor_model=apply_cursor_effort(model, effort),
            orchestrated=True,
        )
    elif selected == CliAdapter.CODEX:
        invocation = codex_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            codex_model=model,
            orchestrated=True,
            run_id=run_id,
        )
    elif selected == CliAdapter.LMSTUDIO:
        invocation = lmstudio_invocation(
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
        invocation = opencode_invocation(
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


def build_triage_invocation(
    *,
    agent_id: str,
    adapter: str,
    prompt: str,
    prompt_file: Path,
    skill_name: str,
    workspace_root: Path,
    workspace=None,
    agent_model: str = "",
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
    judged_on_work: bool = False,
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

    ``agent_model`` is the agent's own `default_model`, passed by the caller
    because this is an adapter layer and must not read agent storage. It is the
    only pin tier a one-shot turn has. See the resolver call below for why.

    ``run_id`` / ``granted_tools`` matter for LM Studio only: that runner has no
    native MCP, so the subprocess needs the control-plane endpoint + tool grant.
    Claude/Cursor CLIs configure MCP themselves.
    `extra_dirs` grants read access to directories outside the workspace root — the
    ticket studio uses it to hand the scoper a cloned reference repo. Only the
    claude adapter can express this, so callers that need it must check the
    effective adapter first rather than assume the grant took.

    ``judged_on_work`` marks a turn nobody watches, and gives it a stage run's guards
    as far as the CLI takes them (`agents/guard_coverage` says which it does not).
    """
    override = env_command_override(
        agent_id=agent_id,
        prompt=prompt,
        prompt_file=prompt_file,
        skill_name=skill_name,
        workspace_root=workspace_root,
    )
    if override is not None:
        return override

    selected = (adapter or "").strip() or resolve_effective_adapter(workspace=workspace)
    warn_if_stash_unguarded(selected)
    # `adapter` is the already-selected harness (chat callers resolve first).
    # Empty means re-resolve: env → ticket → workspace → process default.
    #
    # Workspace already carries any triage/studio runtime overrides. The AGENT
    # tier is threaded, the stage and ticket tiers are not, and the asymmetry is
    # not an omission: an agent's `default_model` is a claim about every lane
    # that runs that agent, and a one-shot turn runs one (lg-milestone-that-1428
    # — `repair`'s Sonnet pin reached stage runs and never the integration merge
    # turns, which ran on the workspace's Opus with nothing recording it). A
    # one-shot turn has no stage and no ticket runtime, so those two tiers stay
    # empty BY CONSTRUCTION rather than by exemption — which is also what keeps
    # a one-shot `ticket_scoper` turn on the workspace model, since the pin aimed
    # at its v3 lane lives on that template's stage.
    #
    # Gated the way `resolve_cli_invocation` gates it (`:1034`), with the same
    # `pin_adapter`: since lg-protocol-executors-1612 an agent declares no CLI,
    # so the remaining `default_model` pins are Claude-authored by construction
    # and there is no per-agent provider to read. The gate still earns its place
    # — an operator who switches the workspace to cursor must not have a claude
    # model id handed to `cursor-agent --model`, and that run drops the pin and
    # takes the workspace's own cursor model instead.
    pins_apply = adapter_model_pins_apply(pin_adapter=CliAdapter.CLAUDE, selected_adapter=selected)
    model = resolve_model_for_adapter(
        selected, workspace, agent_model=agent_model if pins_apply else ""
    )
    effort = resolve_effort_for_adapter(selected, workspace)
    triage_user_prompt = user_prompt or os.environ.get(
        "LOREGARDEN_TRIAGE_USER_PROMPT", DEFAULT_TRIAGE_USER_PROMPT
    )

    if selected == CliAdapter.LOCAL:
        return local_invocation(
            agent_id=agent_id,
            skill_name=skill_name,
            prompt_file=prompt_file,
        )

    if selected == CliAdapter.CLAUDE:
        return claude_triage_invocation(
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
            judged_on_work=judged_on_work,
        )

    if selected == CliAdapter.CURSOR:
        return cursor_triage_invocation(
            prompt=prompt,
            workspace_root=workspace_root,
            triage_user_prompt=triage_user_prompt,
            model=model,
            effort=effort,
            read_only=read_only,
            stream_json=stream_json,
            judged_on_work=judged_on_work,
        )

    if selected == CliAdapter.CODEX:
        invocation = codex_invocation(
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
        return lmstudio_invocation(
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
        return opencode_invocation(
            prompt=f"{triage_user_prompt}\n\n{prompt}",
            workspace_root=workspace_root,
            opencode_model=model,
            opencode_effort=effort,
            read_only=read_only,
        )

    raise ValueError(f"Unknown CLI adapter for triage: {selected}")
