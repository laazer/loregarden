"""Ticket-specific expansion of a human gate's checklist.

`expand_gate_checklist` in `core.workflow_loader` is pure: it turns placeholders
into items given the data. This module is the half that has to touch the
workspace — reading the ticket's branch diff to find the scenes a playtest gate
should tell the operator to open — and keeps that git work out of the core.

It also decides *whose* checklist a gate shows. A stage's checklist is written
once for every ticket the workflow will ever run; the review kit is written by
the agent that just looked at this change. On blobert-sprite-studio-189 the
sprite-batch gate asked the operator to "play each loop" of a style sheet that
had no frames, while the visual-review kit beside it said exactly what to judge.
Where a kit has steps, they are the checklist.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.core.workflow_loader import (
    PLAYTEST_SCENES_PLACEHOLDER,
    expand_gate_checklist,
)
from loregarden.models.domain import Ticket
from loregarden.services.artifact_service import git_base_ref
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.review_kit import ReviewStep, TicketReviewKit
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

#: Files a human can open and run directly. Godot scenes are the only such
#: entry point in the workspaces that use the placeholder today; a workspace
#: whose playable unit is something else adds its suffix here.
SCENE_SUFFIXES = (".tscn",)

logger = logging.getLogger(__name__)

_GIT_TIMEOUT_SECONDS = 20


def _git(repo_root: Path, *args: str):
    return run_git(
        ["-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )


def resolve_playtest_scenes(session: Session, ticket: Ticket) -> list[str] | None:
    """Scene files the ticket's branch changes, or None if that can't be read.

    None is not "no scenes" — it means the workspace repo, the branch, or the
    base ref was unavailable, and the caller must keep the play-the-scenes step
    in generic form rather than dropping it.
    """
    files = _branch_files(session, ticket)
    return None if files is None else _scene_files(files)


def _branch_files(session: Session, ticket: Ticket) -> list[str] | None:
    """Files the ticket's branch changes and keeps, or None if that can't be read."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return None
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return None

    branch = resolve_ticket_branch(ticket)
    if _git(repo_root, "rev-parse", "--verify", branch).returncode != 0:
        return None
    base = git_base_ref(repo_root)
    if base is None:
        return None

    proc = _git(repo_root, "diff", "--name-only", "--diff-filter=d", f"{base}...{branch}")
    if proc.returncode != 0:
        return None
    return _file_names(proc.stdout or "")


def _file_names(output: str) -> list[str]:
    return sorted(line.strip() for line in output.splitlines() if line.strip())


def _scene_files(names: list[str]) -> list[str]:
    return [name for name in names if name.endswith(SCENE_SUFFIXES)]


def review_scenes(files: list[str] | None) -> list[str] | None:
    """The scenes among a ticket's changed files, keeping "could not read" apart from none."""
    return None if files is None else _scene_files(files)


def resolve_review_files(session: Session, ticket: Ticket) -> list[str] | None:
    """Files ``ticket`` changes, read from its own change set; None when git could not say.

    A landed ticket's branch diff against the base goes empty once its
    integration branch reaches the base, which is exactly when a reviewer of
    the combined build still needs the list. A landing merge
    (``landed_sha`` with two parents) holds the ticket's change set on its own:
    ``landed_sha^1..landed_sha``. A fast-forward landing has no such boundary,
    so it falls back to the branch diff, as an unlanded ticket does.
    """
    workspace = workspace_for_ticket(session, ticket)
    if ticket.landed_sha and workspace is not None:
        repo_root = resolve_workspace_root(workspace)
        parents = _git(repo_root, "rev-list", "--parents", "-n", "1", ticket.landed_sha)
        if parents.returncode == 0 and len(parents.stdout.split()) == 3:
            proc = _git(
                repo_root,
                "diff",
                "--name-only",
                "--diff-filter=d",
                f"{ticket.landed_sha}^1",
                ticket.landed_sha,
            )
            if proc.returncode == 0:
                return _file_names(proc.stdout or "")
            logger.warning(
                "could not diff landing %s of %s: %s",
                ticket.landed_sha[:10], ticket.external_id, proc.stderr.strip(),
            )  # fmt: skip
    return _branch_files(session, ticket)


def expand_gate_checklist_for_ticket(
    session: Session, ticket: Ticket, checklist: list[str]
) -> list[str]:
    """`expand_gate_checklist` with the workspace-dependent inputs resolved.

    The scene lookup shells out to git, so it only runs when the checklist
    actually carries the placeholder — which, after the write-path expansion, is
    never true on the read path.
    """
    scenes = None
    if any(item.strip() == PLAYTEST_SCENES_PLACEHOLDER for item in checklist):
        scenes = resolve_playtest_scenes(session, ticket)
    return expand_gate_checklist(ticket, checklist, scenes=scenes)


def review_step_item(step: ReviewStep) -> str:
    """One review-kit step as a checklist line: what to do, what right looks like, and wrong."""
    item = f"{step.action.strip()} Expect: {step.expect.strip()}"
    if step.wrong_if.strip():
        item += f" Wrong if: {step.wrong_if.strip()}"
    return item


def gate_checklist_for_ticket(
    session: Session,
    ticket: Ticket,
    checklist: list[str],
    kit: TicketReviewKit | None,
) -> list[str]:
    """What a human gate on ``ticket`` asks the operator to judge.

    The ticket's review kit steps when it has any, since they were written for
    this change; otherwise the stage's own checklist, expanded for the ticket.
    """
    if kit is not None and kit.steps:
        return [review_step_item(step) for step in kit.steps]
    return expand_gate_checklist_for_ticket(session, ticket, checklist)
