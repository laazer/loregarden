"""Finishing a worktree release that a crash cut short.

`directory_release.release_directory` claims a checkout by renaming it to
`<repo parent>/.worktrees-releasing/<uuid>`, then prunes git's record of it,
then deletes it, and only then is the row settled. A process that dies after
the rename leaves two things nothing used to revisit:

- **the parked checkout** (lg-workflow-integrity-3255). Its name is a fresh
  uuid known only to the dead process: `parked_at` is written only when a
  release FAILS and its restore fails too, and the recorded `worktree_path`
  now reads ABSENT, so the boot sweep settles the row and the bytes stay;
- **git's registration** (lg-workflow-integrity-3254), when the death came
  before the prune. git lists the path as prunable, and the branch stays
  "checked out", so no other worktree can take it and it cannot be deleted.

The finish is the release's own remaining steps, never a judgement of its
own: the release that parked a checkout had already decided, on its premises,
that the checkout goes. A parked checkout a row names in `parked_at` is the
exception, and is left alone: that is a release whose restore failed, which
`directory_release._restore` hands to a person.

A release still running holds `directory_release.park_lock` from its claim to
its delete, and the kernel drops the lock when its holder dies, so a park root
whose lock is free holds only what releases that ended left behind.
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Iterable, Sequence
from pathlib import Path

from loregarden.models.domain import Workspace, Worktree, WorktreeState
from loregarden.services.directory_release import (
    DirectoryState,
    ParkBusy,
    directory_state,
    park_lock,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _services(session: Session) -> dict[Path, tuple[WorktreeService, frozenset[str]]]:
    """One service per repository checkout, with the workspaces that share it.

    Several workspaces can resolve to the same checkout (an empty `repo_path`
    resolves to loregarden's own), and one park root must be finished once.
    A workspace whose checkout is gone is skipped: nothing can be parked beside
    a repository that is not there, and `live_workspaces_have_real_repos` is
    the invariant that reports the workspace itself.
    """
    found: dict[Path, tuple[WorktreeService, set[str]]] = {}
    for workspace in session.exec(select(Workspace)).all():
        repo = resolve_workspace_root(workspace)
        if directory_state(repo) is DirectoryState.ABSENT:
            continue
        service, ids = found.setdefault(repo, (WorktreeService(session, str(repo)), set()))
        ids.add(workspace.id)
    return {repo: (service, frozenset(ids)) for repo, (service, ids) in found.items()}


def _park_roots(session: Session) -> dict[Path, list[WorktreeService]]:
    """Each park root that exists, with every repository that releases into it.

    The park root is the repository's PARENT's `.worktrees-releasing`, so
    sibling checkouts (every workspace under one folder) share one: it is read
    and locked once, and what it held is pruned from each of them, because a
    parked checkout's own `.git` file is the only record of which one it was.
    """
    roots: dict[Path, list[WorktreeService]] = {}
    for service, _ in _services(session).values():
        if directory_state(service.park_root) is DirectoryState.ABSENT:
            continue
        roots.setdefault(service.park_root.resolve(), []).append(service)
    return roots


def _named_by_a_row(session: Session) -> frozenset[str]:
    """Every `parked_at` on record: parked checkouts a person was handed."""
    rows = session.exec(select(Worktree).where(Worktree.parked_at != "")).all()
    return frozenset(row.parked_at for row in rows)


def _unnamed(park_root: Path, named: frozenset[str]) -> list[Path]:
    """The entries of `park_root` no row names, as `release_directory` spelled them.

    `release_directory` records a park as `park_root.resolve() / <uuid>`, so
    that is the spelling compared with `parked_at`.
    """
    root = park_root.resolve()
    with os.scandir(root) as entries:
        parked = sorted(root / entry.name for entry in entries)
    return [path for path in parked if str(path) not in named]


def parked_without_a_row(session: Session) -> list[Path]:
    """Every checkout an interrupted release parked: no release holds it, no row names it.

    A park root whose lock is held is skipped for this pass, whatever it holds:
    a release is running there, and what it parked is not an orphan. The next
    pass reads it again.
    """
    named = _named_by_a_row(session)
    found: list[Path] = []
    for park_root in _park_roots(session):
        try:
            with park_lock(park_root, shared=False):
                found.extend(_unnamed(park_root, named))
        except ParkBusy:  # silent-ok: a release is in flight there; the next pass reads it again
            continue
    return found


def finish_interrupted_releases(session: Session, only: Iterable[Path] | None = None) -> int:
    """Delete what interrupted releases parked, and prune what they registered.

    `only`, when given, limits the delete to those parked paths (the
    invariant's repair passes the ones it detected). Returns how many parked
    checkouts were deleted. Read and deleted under the park root's lock, so a
    release that starts meanwhile waits rather than having its claim taken.

    Run at boot, before `reconcile_worktrees` settles the rows the crash left
    active, and by `releases_leave_no_parked_checkout` on the timer for a
    process that died with no boot after it (a CLI `mcp call`).
    """
    wanted = None if only is None else {str(path) for path in only}
    named = _named_by_a_row(session)
    deleted = 0
    for park_root, services in _park_roots(session).items():
        try:
            with park_lock(park_root, shared=False):
                parked = _unnamed(park_root, named)
                deleted += _finish(
                    services, [p for p in parked if wanted is None or str(p) in wanted]
                )
        except ParkBusy:  # silent-ok: a release is in flight there; the next pass finishes it
            continue
        except OSError:
            # Per park root, so one the kernel will not list does not end the
            # pass (or the boot) with every other repository unvisited.
            logger.warning(
                "Could not finish the interrupted releases under %s; the next pass tries again",
                park_root,
                exc_info=True,
            )
    return deleted


def _finish(services: Sequence[WorktreeService], parked: Sequence[Path]) -> int:
    """The release's remaining steps for `parked`: delete each, then prune once."""
    if not parked:
        return 0
    deleted = 0
    for path in parked:
        try:
            shutil.rmtree(path)
        except OSError:
            logger.warning(
                "Could not delete %s, a checkout a release parked and did not finish "
                "deleting; it stays parked and the next pass tries again",
                path,
                exc_info=True,
            )
            continue
        logger.warning("Finished an interrupted release: deleted the parked checkout %s", path)
        deleted += 1
    # Whether or not every delete took: the registration's directory is gone
    # from its recorded path either way, and that is all the prune reads.
    for service in services:
        service.prune_registrations()
    return deleted


def _prunable_paths(repo: Path) -> set[str]:
    """The registered worktrees of `repo` that git calls prunable: their directory is gone.

    `-z`, because `--porcelain` emits a path raw, and a path containing a
    newline would otherwise forge the attribute lines after it.
    """
    listed = run_git(
        ["worktree", "list", "--porcelain", "-z"],
        cwd=str(repo),
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        raise RuntimeError(
            f"git worktree list failed in {repo} (rc={listed.returncode}): "
            f"{(listed.stderr or '').strip()}"
        )
    prunable: set[str] = set()
    path, attributes = "", []
    for field in [*listed.stdout.split("\0"), ""]:
        if field:
            if field.startswith("worktree "):
                path = field.removeprefix("worktree ")
            else:
                attributes.append(field.split(" ", 1)[0])
            continue
        if path and "prunable" in attributes:
            prunable.add(os.path.realpath(path))
        path, attributes = "", []
    return prunable


def cleaned_rows_still_registered(session: Session) -> list[Worktree]:
    """Settled rows whose checkout is gone while git still registers its path.

    Only a PRUNABLE registration counts: one whose directory is still there is
    `cleaned_worktree_rows_leave_no_checkout`, and no prune would clear it.
    """
    rows = session.exec(
        select(Worktree)
        .where(Worktree.state == WorktreeState.CLEANUP, Worktree.worktree_path != "")
        .order_by(col(Worktree.id))
    ).all()
    found: list[Worktree] = []
    for service, workspace_ids in _services(session).values():
        mine = [row for row in rows if row.workspace_id in workspace_ids]
        if not mine:
            continue
        prunable = _prunable_paths(service.repo_path)
        found.extend(row for row in mine if os.path.realpath(row.worktree_path) in prunable)
    return found


def prune_registrations_of(session: Session, rows: Sequence[Worktree]) -> int:
    """Prune each repository holding one of `rows`; return how many no longer register.

    Counted by reading the registrations again, because a prune that exits 0
    is not the same claim as the path being gone from git's list.
    """
    wanted = {row.id for row in rows}
    if not wanted:
        return 0
    for service, workspace_ids in _services(session).values():
        if any(row.workspace_id in workspace_ids for row in rows):
            service.prune_registrations()
    still = {row.id for row in cleaned_rows_still_registered(session)}
    return len(wanted - still)
