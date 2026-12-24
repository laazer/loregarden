"""Which copy of `.loregarden/instances.yaml` a ticket's instance templates come from.

A workspace's primary checkout is usually on its base branch, and a template
file committed by a tree still in flight is not there yet: blobert's landed on
`integration/blob-sprite-studio-178` and nowhere else, so every ticket under it
asked the visual lane for an instance nothing could resolve. A ticket's
templates are therefore read from the ticket's own tree first, in this order:

1. its active worktree, on disk — where its own stages have been editing;
2. that worktree's branch, when the checkout is gone but the row names one;
3. its tree's integration branch (`target_branch.integration_branch_for`),
   which holds every sibling's landed work.

None of them having the file is not an error: the caller falls back to the
primary checkout, which is also what a ticket with no tree of its own gets, and
then to the base branch as landed (`landed_copy`). The checkout alone is not
enough: loremaker's sat on a feature branch while the file was on `master`, so
lmkr-proof-three-33 was held for a file that had landed (2026-12-23).
A copy that exists but cannot be read is an error, carried on the copy and
reported where the template set is shown, never swapped for another copy.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from lore_eden.instances import (
    TemplateFileError,
    TemplateSpec,
    load_template_file,
    parse_template_file,
)
from loregarden.models.domain import Ticket, WorkItemType, Workspace
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.remote_base import REMOTE
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.tree_root import TargetBranchError, subtree_root
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Where a workspace commits its templates, relative to its repo root.
TEMPLATE_FILE = Path(".loregarden") / "instances.yaml"

#: `git rev-parse --verify --quiet` exits 1, and only 1, for a ref that is not there.
_NO_SUCH_REF = 1


@dataclass(frozen=True)
class TemplateFileCopy:
    """One copy of the template file: a path on disk, or a blob read from a branch."""

    #: Where it was read, for a person: a path, or `<branch>:<file>`.
    location: str
    path: Path | None = None
    text: str = ""
    #: Why the copy exists but could not be read; empty when it was.
    error: str = ""

    def specs(self) -> list[TemplateSpec]:
        """The templates it declares, or :class:`TemplateFileError` saying why not."""
        if self.error:
            raise TemplateFileError(self.error)
        if self.path is not None:
            return load_template_file(self.path)
        return parse_template_file(self.text, source=self.location)


def primary_copy(repo_root: Path) -> TemplateFileCopy:
    path = repo_root / TEMPLATE_FILE
    return TemplateFileCopy(location=str(path), path=path)


def landed_copy(workspace: Workspace, repo_root: Path) -> TemplateFileCopy | None:
    """The file on the workspace's base branch, origin's before the local one.

    Origin's as last fetched: nothing is fetched here, since this is read on
    every launch and listing.
    """
    base = base_branch(workspace)
    return _ref_copy(repo_root, f"refs/remotes/{REMOTE}/{base}", f"{REMOTE}/{base}") or _ref_copy(
        repo_root, f"refs/heads/{base}", base
    )


def ticket_copy(session: Session, ticket: Ticket, repo_root: Path) -> TemplateFileCopy | None:
    """The ticket's own copy of the file, or None when no tree of the ticket commits it."""
    worktree = WorktreeService(session, str(repo_root)).active_worktree_for_ticket(ticket.id)
    branches: list[str] = []
    if worktree is not None:
        if worktree.worktree_path:
            on_disk = Path(worktree.worktree_path) / TEMPLATE_FILE
            if on_disk.is_file():
                return TemplateFileCopy(location=str(on_disk), path=on_disk)
        if worktree.branch:
            branches.append(worktree.branch)
    integration = _integration_branch(session, ticket)
    if integration and integration not in branches:
        branches.append(integration)
    for branch in branches:
        found = _branch_copy(repo_root, branch)
        if found is not None:
            return found
    return None


def _integration_branch(session: Session, ticket: Ticket) -> str:
    try:
        return integration_branch_for(subtree_root(session, ticket))
    except TargetBranchError as exc:
        if ticket.work_item_type is not WorkItemType.INITIATIVE:
            logger.warning(
                "%s has no tree to read the template from; using the primary checkout: %s",
                ticket.external_id,
                exc,
            )
        # silent-ok: an initiative roots no tree, so it has no branch to read; the primary checkout answers
        return ""


def _branch_copy(repo_root: Path, branch: str) -> TemplateFileCopy | None:
    """The file as committed on local ``branch``, or None when the branch or the file is absent."""
    return _ref_copy(repo_root, f"refs/heads/{branch}", branch)


def _ref_copy(repo_root: Path, ref: str, name: str) -> TemplateFileCopy | None:
    """The file as committed at ``ref``, called ``name`` where a person reads it."""
    blob = f"{ref}:{TEMPLATE_FILE.as_posix()}"
    location = f"{name}:{TEMPLATE_FILE.as_posix()}"
    try:
        exists = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if exists.returncode == _NO_SUCH_REF:
            return None
        if exists.returncode != 0:
            # Not a repository, or git broken: the primary checkout is still a
            # real answer, so fall back to it — but say why the ticket's own
            # tree was not consulted.
            logger.warning(
                "could not look for %s in %s, so its instance templates come from the "
                "primary checkout: %s",
                ref,
                repo_root,
                exists.stderr.strip(),
            )
            return None
        listed = _git(repo_root, "ls-tree", "--name-only", ref, "--", TEMPLATE_FILE.as_posix())
        if listed.returncode != 0:
            return TemplateFileCopy(
                location=location, error=f"cannot list {location}: {listed.stderr.strip()}"
            )
        if not listed.stdout.strip():
            return None
        shown = _git(repo_root, "show", blob)
    except OSError as exc:
        logger.warning(
            "git could not run in %s, so its instance templates come from the primary checkout: %s",
            repo_root,
            exc,
        )
        return None
    if shown.returncode != 0:
        return TemplateFileCopy(
            location=location, error=f"cannot read {location}: {shown.stderr.strip()}"
        )
    return TemplateFileCopy(location=location, text=shown.stdout)


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run_git(list(args), cwd=repo_root, capture_output=True, text=True, check=False)
