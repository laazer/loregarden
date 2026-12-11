"""Codex CLI invocations (`codex exec --json`), for stage runs, handoffs and chat."""

import logging
from pathlib import Path

from loregarden.agents.cli_invocation import (
    CliInvocation,
    append_model_flag,
    cli_bin,
)
from loregarden.agents.mcp_context import (
    append_mcp_cli_args,
    chat_turn_env,
)
from loregarden.services.git.git_subprocess import (
    GitDirsUnresolved,
    linked_worktree_git_dirs,
)

logger = logging.getLogger(__name__)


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


def codex_invocation(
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
        cli_bin("codex", "LOREGARDEN_CODEX_BIN"),
        "exec",
        "--json",
        "--cd",
        str(workspace_root),
    ]
    if grant_git_dirs:
        argv.extend(_codex_git_dir_flags(workspace_root))
    append_model_flag(argv, codex_model)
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
