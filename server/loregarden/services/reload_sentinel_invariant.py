"""Loregarden's reload sentinel is in no other workspace's shipping branches.

`server/.self-improve-restart` reloads loregarden's dev server and nothing else.
lmkr-execution-leaves-13's repair agent touched one in loremaker, and the
stage-end `add -A` committed it onto the integration branch (4e2b9410). Every
commit sweep now leaves it out (`own_tree_files._own_reload_sentinel`), so one at
the tip of a workspace's default or integration branch means a writer got past
that.

Only those branches: they are what ships. A finished ticket branch keeps its
history, and a live one inherits a removal on its next refresh.

Reported, not repaired: removing it is a commit on someone's branch.
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.reload_sentinel import RELOAD_SENTINEL, SELF_IMPROVE_WORKSPACE
from loregarden.services.repo_default_branch import default_branch
from sqlmodel import Session

logger = logging.getLogger(__name__)

_HEADS = "refs/heads/"


def branches_holding_the_sentinel(repo: Path) -> list[str]:
    """The default and integration branches of ``repo`` whose tip has the sentinel.

    Two git calls whatever the branch count. A git that cannot answer is logged
    and reports nothing for this repository.
    """
    listed = run_git(
        ["for-each-ref", "--format=%(refname:short)", f"{_HEADS}{INTEGRATION_PREFIX}"],
        cwd=str(repo),
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        logger.warning(
            "cannot list integration branches in %s: %s", repo, listed.stderr.strip()[:400]
        )
        return []
    branches = sorted({default_branch(repo), *listed.stdout.split()})
    probe = run_git(
        ["cat-file", "--batch-check=%(objecttype)"],
        cwd=str(repo),
        check=False,
        capture_output=True,
        text=True,
        input="".join(f"{_HEADS}{branch}:{RELOAD_SENTINEL}\n" for branch in branches),
    )
    if probe.returncode != 0:
        logger.warning("cannot read branch tips in %s: %s", repo, probe.stderr.strip()[:400])
        return []
    answers = probe.stdout.splitlines()
    return [branch for branch, kind in zip(branches, answers, strict=True) if kind == "blob"]


def _workspace_repos(session: Session) -> list[tuple[Workspace, Path]]:
    return [
        (workspace, Path(workspace.repo_path))
        for workspace in active_workspaces(session)
        if workspace.slug != SELF_IMPROVE_WORKSPACE
        and workspace.repo_path
        and (Path(workspace.repo_path) / ".git").exists()
    ]


def _detect(session: Session) -> list[Violation]:
    """`entered_at` is None: the commit's date is not the moment it reached the tip."""
    return [
        Violation(
            subject_id=f"{workspace.id}:{branch}",
            ticket_id=None,
            entered_at=None,
            detail=(
                f"{workspace.slug}: '{branch}' holds {RELOAD_SENTINEL}, loregarden's reload "
                "sentinel, which does nothing there"
            ),
        )
        for workspace, repo in _workspace_repos(session)
        for branch in branches_holding_the_sentinel(repo)
    ]


RELOAD_SENTINEL_STAYS_IN_LOREGARDEN = Invariant(
    name="reload_sentinel_stays_in_loregarden",
    ticket="lg-milestone-that-2860",
    statement=(
        "no workspace but loregarden holds the dev-server reload sentinel at the tip of its "
        "default or an integration branch"
    ),
    detect=_detect,
    repair=None,
    unrepaired_action=(
        f"commit the removal of {RELOAD_SENTINEL} on the named branch (`git rm` in a "
        "throwaway worktree of it)"
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 1),
    prevented_by=(
        "server/tests/test_reload_sentinel_stays_home.py::"
        "test_the_stage_end_commit_leaves_a_touched_sentinel_out"
    ),
)
