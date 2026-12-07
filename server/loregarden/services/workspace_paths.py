"""Resolve per-workspace filesystem roots.

Each workspace's ``repo_path`` points at the target project checkout. Agent runs
execute with that repo as cwd and load ``agent_context/`` from there.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import AgentRun, Workspace, Worktree
from sqlmodel import Session

logger = logging.getLogger(__name__)


def resolve_run_root(session: Session, run: AgentRun, workspace_root: Path) -> Path:
    """The checkout one run executes in.

    Its worktree when it has one, and the shared workspace checkout otherwise.
    A recorded worktree whose directory is gone falls back rather than failing:
    the run's work still belongs somewhere, and a missing worktree is a cleanup
    race, not a reason to fail the ticket.
    """
    if not run.worktree_id:
        return workspace_root

    worktree = session.get(Worktree, run.worktree_id)
    if not worktree or not worktree.worktree_path:
        return workspace_root

    path = Path(worktree.worktree_path)
    if not path.is_dir():
        logger.warning(
            "Worktree %s for run %s is missing at %s; running in the workspace checkout",
            worktree.id,
            run.id,
            path,
        )
        return workspace_root
    return path


def empty_repo_path_reason(workspace: Workspace) -> str | None:
    """Why `workspace` records no path at all, or None when it records one.

    The empty string is not a path. `resolve_repo_path` maps it onto
    loregarden's own checkout, which is a git repository — so a workspace
    recorded that way reads as ready, and anything that writes at a workspace
    root would write into loregarden itself and report it already done. Two
    *active* workspaces (`ws`, `other-tenant`) are recorded that way, measured
    read-only on the live database 2026-12-05.

    `loregarden`'s own recorded "." is a path and keeps meaning its own root;
    only the empty string is refused.
    """
    if workspace.repo_path.strip():
        return None
    return (
        f"Workspace {workspace.slug} records an empty repo_path, so it has no repository: "
        "the empty string is not a path, and resolving it would reach loregarden's own "
        "checkout. Set repo_path to this project's checkout."
    )


def resolve_repo_path(raw: str) -> Path:
    """Where a workspace ``repo_path`` points: relative paths are from loregarden's own root."""
    path = Path(raw.strip() or ".")
    if not path.is_absolute():
        path = settings.repo_root / path
    return path.resolve()


def resolve_workspace_root(workspace: Workspace) -> Path:
    return resolve_repo_path(workspace.repo_path or ".")


def resolve_agent_context_dir(workspace: Workspace) -> Path:
    return resolve_workspace_root(workspace) / "agent_context"


def workspace_repo_exists(workspace: Workspace) -> bool:
    return resolve_workspace_root(workspace).is_dir()
