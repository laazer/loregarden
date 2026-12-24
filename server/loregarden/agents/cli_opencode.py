"""opencode invocations (`opencode run --format json`), for stage runs, handoffs and chat."""

import os
import shlex
from pathlib import Path

from loregarden.agents.cli_hook_settings import (
    permission_bypass_enabled,
)
from loregarden.agents.cli_invocation import (
    CliInvocation,
    cli_bin,
)
from loregarden.agents.mcp_context import (
    mcp_cli_env,
)

DEFAULT_OPENCODE_USER_PROMPT = (
    "Execute the Loregarden stage task in the attached prompt file. "
    "Work in the workspace directory and complete the stage deliverables."
)


def opencode_invocation(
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
    treating a long turn as a hung process (see `codex_invocation`).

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
        cli_bin("opencode", "LOREGARDEN_OPENCODE_BIN"),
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
