"""cursor-agent invocations: print-mode stage runs and handoffs, resumes, and
one-shot chat turns. Cursor cannot be bridged (no `--input-format`).
"""

import os
import shlex
from dataclasses import replace
from pathlib import Path

from loregarden.agents.cli_hook_settings import (
    CURSOR_GUARD_PLUGIN,
    cursor_http_guard_env,
    permission_bypass_enabled,
)
from loregarden.agents.cli_invocation import (
    CliInvocation,
    append_model_flag,
    cli_bin,
)
from loregarden.agents.mcp_context import (
    append_mcp_cli_args,
)
from loregarden.config import settings
from loregarden.services.cli_settings import (
    apply_cursor_effort,
)

DEFAULT_CURSOR_USER_PROMPT = (
    "Execute the Loregarden stage task below. Work in the workspace and complete "
    "the stage deliverables.\n\n"
)


def cursor_print_invocation(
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
        cli_bin("cursor-agent", "LOREGARDEN_CURSOR_BIN"),
        "agent",
        "-p",
        "--output-format",
        output_format,
        "--workspace",
        str(workspace_root),
        "--plugin-dir",
        str(CURSOR_GUARD_PLUGIN),
    ]
    # Partial deltas only apply with print + stream-json; skip when the operator
    # forces text (or another format) via LOREGARDEN_CURSOR_OUTPUT_FORMAT.
    if output_format == "stream-json":
        fmt_idx = argv.index("--output-format")
        argv.insert(fmt_idx + 2, "--stream-partial-output")
    append_model_flag(argv, cursor_model)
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
        env=cursor_http_guard_env() if orchestrated else {},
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


def cursor_triage_invocation(
    *,
    prompt: str,
    workspace_root: Path,
    triage_user_prompt: str,
    model: str,
    effort: str,
    read_only: bool,
    stream_json: bool,
    judged_on_work: bool = False,
) -> CliInvocation:
    """Cursor's one-shot chat invocation — see ``build_triage_invocation``."""
    argv = [
        cli_bin("cursor-agent", "LOREGARDEN_CURSOR_BIN"),
        "agent",
        "-p",
        "--output-format",
        "stream-json" if stream_json else "text",
        "--trust",
    ]
    if stream_json:
        # Cursor's token deltas ride on `--stream-partial-output`, which is
        # only legal with stream-json (see `cursor_print_invocation`).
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
            str(CURSOR_GUARD_PLUGIN),
            f"{triage_user_prompt}\n\n{prompt}",
        ]
    )
    # Cursor has no `--effort` flag and folds the level into the id, so this
    # one value is what argv carries and what the run row records.
    cursor_model = apply_cursor_effort(model, effort)
    append_model_flag(argv, cursor_model)
    extra = os.environ.get("LOREGARDEN_CURSOR_AGENT_ARGS")
    if extra:
        argv[2:2] = shlex.split(extra)
    append_mcp_cli_args(argv, adapter="cursor", orchestrated=False)
    return CliInvocation(
        argv=argv,
        env=cursor_http_guard_env() if judged_on_work else {},
        adapter="cursor",
        cwd=str(workspace_root),
        model=cursor_model,
        effort=effort,
    )
