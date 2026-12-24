"""Invocations of loregarden's own Python runners: the local stub and LM Studio."""

import os
import sys
from pathlib import Path

from loregarden.agents.cli_invocation import (
    CliInvocation,
)
from loregarden.agents.mcp_context import (
    resolve_mcp_url,
)


def local_invocation(*, agent_id: str, skill_name: str, prompt_file: Path) -> CliInvocation:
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


def lmstudio_invocation(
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
