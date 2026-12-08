"""Resolve per-workspace filesystem roots.

Each workspace's ``repo_path`` points at the target project checkout. Agent runs
execute with that repo as cwd and load ``agent_context/`` from there.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import assert_never

from loregarden.config import settings
from loregarden.models.domain import AgentRun, Workspace, WorkspaceRootReason, Worktree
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


def resolve_repo_path(raw: str) -> Path:
    """Where a workspace ``repo_path`` points: relative paths are from loregarden's own root."""
    path = Path(raw.strip() or ".")
    if not path.is_absolute():
        path = settings.repo_root / path
    return path.resolve()


def resolve_workspace_root(workspace: Workspace) -> Path:
    return resolve_repo_path(workspace.repo_path or ".")


def resolve_workspace_root_with_reason(workspace: Workspace) -> tuple[Path, WorkspaceRootReason]:
    """The root `resolve_workspace_root` returns, plus which rung produced it.

    The one place the three rungs are decided, in this precedence:

    1. ``repo_path`` strips to nothing. The empty string is not a path, and
       `resolve_repo_path` maps it onto loregarden's own checkout, which is a
       git repository — so the workspace reads as ready and anything writing at
       a workspace root would write into loregarden itself. The returned Path is
       still that resolved stand-in root: nothing is raised, nothing is None,
       because callers that only want the path must keep getting one. Two
       *active* workspaces (``ws``, ``other-tenant``) are recorded that way,
       measured read-only on the control-plane database 2026-12-06.
    2. Otherwise the resolved root is not a directory — missing, or a file.
    3. Otherwise ordinary.

    The empty rung outranks the second deliberately: resolving the empty string
    can itself miss a directory, and the operator's problem there is still the
    unrecorded ``repo_path`` rather than whatever it resolved to.

    `resolve_workspace_root` keeps its own signature and answer (its ~254 call
    sites want a path and nothing else), and this delegates to it so the two
    cannot drift into resolving the same workspace two different ways.
    """
    root = resolve_workspace_root(workspace)
    if not workspace.repo_path.strip():
        return root, WorkspaceRootReason.EMPTY_REPO_PATH
    if not root.is_dir():
        return root, WorkspaceRootReason.ROOT_NOT_A_DIRECTORY
    return root, WorkspaceRootReason.ORDINARY


def resolve_agent_context_dir(workspace: Workspace) -> Path:
    return resolve_workspace_root(workspace) / "agent_context"


def workspace_repo_exists(workspace: Workspace) -> bool:
    """Whether this workspace's root is a repository directory to work in.

    Exhaustive over the vocabulary, and every member keeps the answer the bare
    ``is_dir()`` gave before it: `GET /api/workspaces`' ``repo_exists`` field is
    rendered, and moving it for any live row is sibling lg-carry-product-823's
    decision rather than this one's.
    """
    _, reason = resolve_workspace_root_with_reason(workspace)
    match reason:
        case WorkspaceRootReason.ORDINARY:
            return True
        case WorkspaceRootReason.ROOT_NOT_A_DIRECTORY:
            return False
        # ceiling: the 2 active workspaces with an empty repo_path (ws, other-tenant) read as repo_exists=true — upgrade: lg-carry-product-823 decides whether an empty repo_path is a missing repository in this payload
        case WorkspaceRootReason.EMPTY_REPO_PATH:
            return True
        case _ as unreachable:
            assert_never(unreachable)
